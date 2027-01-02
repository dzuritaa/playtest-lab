using System;
using System.IO;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using UnityEditor;
using UnityEngine;

namespace PlaytestLab.Editor
{
    internal sealed class PlaytestWindow : EditorWindow
    {
        [Serializable] private sealed class Round
        {
            public string round_id, name, browser_origin;
            public bool is_test, accepts_collection;
            public string Title => (is_test ? "Synthetic · " : "Human · ") + name + (accepts_collection ? "" : " (unavailable)");
        }

        [Serializable] private sealed class Response
        {
            public bool ok;
            public Round[] rounds;
            public TelemetryConfiguration configuration;
            public string round_id;
            public int accepted_events;
        }

        private static readonly string[] OutcomeLabels = { "completed", "failed", "abandoned" };

        [NonSerialized] private string server = "", project = "", token = "";
        [NonSerialized] private Round[] rounds;
        [NonSerialized] private HttpClient connection;
        [NonSerialized] private string notice;
        private MessageType severity;
        private int selection, checkpoint, outcome;
        [NonSerialized] private bool busy;
        private Vector2 scroll;

        [MenuItem("Tools/Playtest Lab")]
        private static void Open() => GetWindow<PlaytestWindow>("Playtest Lab");

        private static string PrefsPrefix()
        {
            using var sha = SHA256.Create();
            byte[] hash = sha.ComputeHash(Encoding.UTF8.GetBytes(Application.dataPath ?? ""));
            var hex = new StringBuilder(16);
            for (int i = 0; i < 8; i++) hex.Append(hash[i].ToString("x2"));
            return "PlaytestLab." + hex + ".";
        }

        private void OnEnable()
        {
            string prefix = PrefsPrefix();
            server = EditorPrefs.GetString(prefix + "Server", "");
            project = EditorPrefs.GetString(prefix + "Project", "");
            token = "";
        }

        private void SaveConnectionPrefs()
        {
            string prefix = PrefsPrefix();
            EditorPrefs.SetString(prefix + "Server", server ?? "");
            EditorPrefs.SetString(prefix + "Project", project ?? "");
        }

        private void OnDisable() => Disconnect();
        private void OnSelectionChange() => Repaint();
        private void OnInspectorUpdate() { if (EditorApplication.isPlaying) Repaint(); }

        private void Disconnect()
        {
            connection?.Dispose();
            connection = null;
            token = "";
            rounds = null;
            busy = false;
            selection = 0;
        }

        private void Status(string text, MessageType type = MessageType.Info)
        {
            notice = text;
            severity = type;
            Repaint();
        }

        private void OnGUI()
        {
            scroll = EditorGUILayout.BeginScrollView(scroll);
            EditorGUILayout.Space();
            if (!EditorApplication.isPlayingOrWillChangePlaymode)
            {
                using (new EditorGUI.DisabledScope(busy))
                {
                    EditorGUILayout.LabelField("Connect a project", EditorStyles.boldLabel);
                    if (rounds == null)
                    {
                        EditorGUILayout.HelpBox("Use a temporary Editor token from your project. Check the server address before connecting.", MessageType.Info);
                        string nextServer = EditorGUILayout.TextField("Server URL", server);
                        string nextProject = EditorGUILayout.TextField("Project ID", project);
                        if (nextServer != server || nextProject != project)
                        {
                            server = nextServer;
                            project = nextProject;
                            SaveConnectionPrefs();
                        }
                        token = EditorGUILayout.PasswordField("Temporary token", token);
                        if (GUILayout.Button("Connect")) Connect();
                    }
                    else
                    {
                        EditorGUILayout.LabelField(server, EditorStyles.wordWrappedLabel);
                        if (rounds.Length != 0) RoundControls();
                        if (GUILayout.Button("Refresh rounds")) Request();
                        if (GUILayout.Button("Disconnect")) { Disconnect(); Status("Disconnected."); }
                    }
                    if (GUILayout.Button("Import final JSON instead")) ChooseFile();
                }
            }
            if (busy) EditorGUILayout.HelpBox("Contacting the server…", MessageType.Info);
            else if (notice != null) EditorGUILayout.HelpBox(notice, severity);
            EditorGUILayout.Space();
            EditorGUILayout.LabelField("Active scene", EditorStyles.boldLabel);
            try { SceneControls(PlaytestSetup.ClientInScene()); }
            catch (InvalidOperationException error) { EditorGUILayout.HelpBox(error.Message, MessageType.Error); }
            EditorGUILayout.EndScrollView();
        }

        private void RoundControls()
        {
            selection = EditorGUILayout.Popup("Round", selection, Array.ConvertAll(rounds, item => item.Title));
            var round = rounds[selection];
            EditorGUILayout.LabelField("WebGL origin", string.IsNullOrEmpty(round.browser_origin) ? "Not configured" : round.browser_origin);
            if (GUILayout.Button("Import into scene")) Request(round);
            if (round.is_test && round.accepts_collection && GUILayout.Button("Send synthetic test")) Request(round, true);
        }

        private void SceneControls(PlaytestClient client)
        {
            if (client != null && EditorApplication.isPlayingOrWillChangePlaymode)
            {
                EditorGUILayout.LabelField(client.HasConsent ? "Sharing · " + client.PendingEvents + " pending" : "Sharing off");
                if (!string.IsNullOrEmpty(client.LastError)) EditorGUILayout.HelpBox(client.LastError, MessageType.Warning);
                return;
            }
            if (client == null || client.configuration == null)
            {
                EditorGUILayout.LabelField("Import settings to configure this scene.", EditorStyles.wordWrappedLabel);
                return;
            }
            TelemetryConfiguration config;
            try { config = TelemetryProtocol.ParseConfiguration(client.configuration.text); }
            catch (ArgumentException exc) { EditorGUILayout.HelpBox("Invalid configuration: " + exc.Message, MessageType.Error); return; }
            catch (Exception exc) { EditorGUILayout.HelpBox("Invalid configuration: " + exc.Message, MessageType.Error); return; }
            EditorGUILayout.LabelField(config.is_test ? "Synthetic round" : "Human round", config.round_id);
            EditorGUILayout.LabelField(config.server_url, EditorStyles.wordWrappedLabel);
            if (!client.isActiveAndEnabled) EditorGUILayout.HelpBox("Enable the client and its GameObject.", MessageType.Warning);
            if (GUILayout.Button("Select Playtest Client")) Selection.activeGameObject = client.gameObject;
            if (!client.TryGetComponent<PlaytestConsent>(out _) && GUILayout.Button("Add consent screen"))
                Undo.AddComponent<PlaytestConsent>(client.gameObject);

            var target = Selection.activeGameObject;
            var names = config.definition.checkpoints;
            if (names.Length > 0)
            {
                EditorGUILayout.Space();
                checkpoint = EditorGUILayout.Popup("Checkpoint", Mathf.Clamp(checkpoint, 0, names.Length - 1), names);
                bool validCheckpoint = target != null && target.scene == client.gameObject.scene && !target.TryGetComponent<PlaytestCheckpoint>(out _);
                EditorGUILayout.HelpBox("Select a scene object, then connect its Playtest Checkpoint → Reach() to a UnityEvent or enable On Enable in the Inspector.", MessageType.Info);
                using (new EditorGUI.DisabledScope(!validCheckpoint))
                    if (GUILayout.Button("Add checkpoint to selection")) PlaytestSetup.AddCheckpoint(client, target, names[checkpoint]);
            }

            EditorGUILayout.Space();
            outcome = EditorGUILayout.Popup("Run outcome", Mathf.Clamp(outcome, 0, OutcomeLabels.Length - 1), OutcomeLabels);
            bool validFinish = target != null && target.scene == client.gameObject.scene && !target.TryGetComponent<PlaytestFinish>(out _);
            using (new EditorGUI.DisabledScope(!validFinish))
                if (GUILayout.Button("Add finish to selection"))
                    PlaytestSetup.AddFinish(client, target, (PlaytestOutcome)outcome);
        }

        private void ChooseFile()
        {
            string path = EditorUtility.OpenFilePanel("Select final Playtest Lab JSON", "", "json");
            if (string.IsNullOrEmpty(path)) return;
            try
            {
                if (new FileInfo(path).Length > 65536) throw new ArgumentException("Configuration file exceeds 64 KiB.");
                var config = PlaytestSetup.FinalConfiguration(File.ReadAllText(path));
                Disconnect();
                Install(config);
            }
            catch (ArgumentException exc) { Status("Cannot import: " + exc.Message, MessageType.Error); }
            catch (Exception exc) { Status("Cannot import: " + exc.Message, MessageType.Error); }
            GUIUtility.ExitGUI();
        }

        private void Install(TelemetryConfiguration config)
        {
            PlaytestSetup.Install(config);
            Status("Assigned the " + (config.is_test ? "synthetic" : "human") + " round. Save the scene before building.");
        }

        private void Connect()
        {
            try { server = TelemetryProtocol.ServerOrigin(server.Trim()); }
            catch (ArgumentException exc) { Status(exc.Message, MessageType.Error); return; }
            project = project.Trim();
            SaveConnectionPrefs();
            if (!TelemetryProtocol.IsId(project) || !Regex.IsMatch(token.Trim(), @"\Aptl_[A-Za-z0-9_-]{43}\z"))
            {
                Status("Check the project ID and temporary token.", MessageType.Error);
                return;
            }
            connection = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false, UseCookies = false }) {
                BaseAddress = new Uri(server + "/api/playtests/v1/projects/" + project + "/rounds/"),
                MaxResponseContentBufferSize = 262144, Timeout = TimeSpan.FromSeconds(15)
            };
            connection.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", token.Trim());
            token = "";
            Request();
        }

        private async void Request(Round round = null, bool probe = false)
        {
            if (probe && (round == null || !round.is_test || !round.accepts_collection)) return;
            var scene = UnityEngine.SceneManagement.SceneManager.GetActiveScene();
            busy = true;
            var client = connection;
            try
            {
                string path = round == null ? "" : round.round_id + (probe ? "/probe/" : "/config/");
                using var result = probe ? await client.PostAsync(path, null) : await client.GetAsync(path);
                if (connection != client) return;
                if (!result.IsSuccessStatusCode)
                {
                    int status = (int)result.StatusCode;
                    Status("HTTP " + status + ". Check the token, project and round availability.", MessageType.Error);
                    if (status == 401 || status == 403 || round == null) Disconnect();
                    return;
                }
                var data = JsonUtility.FromJson<Response>(await result.Content.ReadAsStringAsync());
                if (connection != client || EditorApplication.isPlayingOrWillChangePlaymode) return;
                if (data == null || !data.ok) throw new FormatException("Server returned an unexpected response.");
                if (round == null)
                {
                    if (data.rounds == null || Array.Exists(data.rounds, item => item == null || !TelemetryProtocol.IsId(item.round_id)))
                        throw new FormatException("Server returned an invalid rounds list.");
                    rounds = data.rounds;
                    selection = 0;
                    Status(rounds.Length == 0 ? "Open a standard round in the panel first." : "Connected. Choose a round.");
                }
                else if (probe)
                {
                    if (!round.is_test || data.round_id != round.round_id || data.accepted_events <= 0)
                        throw new FormatException("Server returned an invalid synthetic probe response.");
                    Status("Server accepted " + data.accepted_events + " synthetic observations in " + round.name + ".");
                }
                else
                {
                    var config = PlaytestSetup.FinalConfiguration(JsonUtility.ToJson(data.configuration));
                    if (TelemetryProtocol.ServerOrigin(config.server_url) != server || config.round_id != round.round_id || config.is_test != round.is_test)
                        throw new FormatException("Downloaded configuration does not match the selected round.");
                    if (scene != UnityEngine.SceneManagement.SceneManager.GetActiveScene())
                    {
                        Status("Scene changed. Import again in the intended scene.", MessageType.Warning);
                        return;
                    }
                    Install(config);
                }
            }
            catch (ArgumentException exc)
            {
                if (connection == client)
                {
                    Status("Import rejected: " + exc.Message, MessageType.Error);
                    if (round == null) Disconnect();
                }
            }
            catch (TaskCanceledException)
            {
                if (connection == client)
                {
                    Status("Request timed out. Check the server address and network connection.", MessageType.Error);
                    if (round == null) Disconnect();
                }
            }
            catch (HttpRequestException exc)
            {
                if (connection == client)
                {
                    Status("Network error: " + exc.Message, MessageType.Error);
                    if (round == null) Disconnect();
                }
            }
            catch (Exception exc)
            {
                if (connection == client)
                {
                    Status("Request failed: " + exc.Message, MessageType.Error);
                    if (round == null) Disconnect();
                }
            }
            finally { if (connection == client) { busy = false; Repaint(); } }
        }
    }
}
