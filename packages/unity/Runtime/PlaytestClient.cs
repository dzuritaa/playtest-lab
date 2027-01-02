using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using UnityEngine;
using UnityEngine.Networking;

namespace PlaytestLab
{
    /// <summary>Unity desktop and WebGL client. Collection starts only after SetConsent(true).</summary>
    public sealed class PlaytestClient : MonoBehaviour
    {
        public TextAsset configuration;
        [SerializeField] private bool dontDestroyOnLoad;
        [SerializeField] private int flushEventCount = 16;
        [SerializeField] private float flushIntervalSeconds = 5f;
        [SerializeField] private float persistIntervalSeconds = 5f;

        public string LabelSha256 => string.IsNullOrEmpty(config?.label_sha256) ? null : config.label_sha256;
        public string LabelUrl => config == null ? null : config.server_url.TrimEnd('/') + "/playtests/labels/" + config.round_id + "/";
        public string ConfigurationWarning => config?.label_status == "draft" && !config.is_test
            ? "DRAFT: the data label may change. Download the FINAL configuration after opening the round before collecting player data."
            : null;
        public static bool SessionOnly => Application.platform == RuntimePlatform.WebGLPlayer;
        public bool HasConsent { get; private set; }
        public bool HasActiveRun => HasConsent && runId != null;
        public string LastError { get; private set; }
        public int PendingEvents => journal == null ? 0 : pendingEventCount;

        private const int MaxPending = 512, MaxHistory = 1024, MaxDiskBytes = 8 * 1024 * 1024;
        private static PlaytestClient owner;
        private TelemetryConfiguration config;
        private Journal journal;
        private string storage, runId, sessionId;
        private FileStream storageLock;
        private UnityWebRequest request;
        private Coroutine sender;
        private int sequence, missing, pendingEventCount;
        private bool focused = true, applicationPaused, gameplayPaused, blocked, journalDirty, flushRequested;
        private double lastTick, activeSeconds, backgroundSeconds, excludedSeconds;
        private double lastPersistTime, oldestUnsealedAt = -1;

        private readonly object writeLock = new object();
        private string pendingWritePath;
        private byte[] pendingWriteBytes;
        private Exception lastWriteException;
        private Task writerTask;

        [Serializable] private sealed class Receipt { public string receipt_id, batch_id; public int accepted_events; }

        private void Awake()
        {
            if (owner != null && owner != this) { enabled = false; LastError = "Another Playtest Lab client is active."; return; }
            owner = this;
            if (dontDestroyOnLoad && Application.isPlaying) DontDestroyOnLoad(gameObject);
            if (configuration != null) Configure(configuration.text);
        }

        public bool Configure(string json)
        {
            if (HasConsent || journal != null || storageLock != null) { LastError = "Stop collection before changing configuration."; return false; }
            try
            {
                config = TelemetryProtocol.ParseConfiguration(json);
                if (ConfigurationWarning != null) Debug.LogWarning(ConfigurationWarning);
                if (SessionOnly)
                {
                    if (!config.server_url.StartsWith("https://", StringComparison.OrdinalIgnoreCase)
                        || !Application.absoluteURL.StartsWith("https://", StringComparison.OrdinalIgnoreCase))
                        throw new ArgumentException("WebGL requires HTTPS for both the game and the server.");
                }
                else storage = Path.Combine(Application.persistentDataPath, "playtest-lab-" + config.round_id + ".json");
                LastError = null;
                return true;
            }
            catch (ArgumentException exc) { config = null; LastError = exc.Message + " Validate it with the CLI."; return false; }
            catch (Exception) { config = null; LastError = "Invalid Playtest Lab configuration. Validate it with the CLI."; return false; }
        }

        /// <summary>Use only on player request. Pass the result privately to the operator, never to logs.</summary>
        public string GetDeletionId() => ReadLocalRecord()?.tester_id;

        private Journal ReadLocalRecord()
        {
            if (config == null || owner != this || !enabled) { LastError = "Configure the active client first."; return null; }
            if (journal != null) return journal;
            if (SessionOnly) { LastError = "No record in this session. Check a saved export for tester_id."; return null; }
            WaitForWriter();
            // Never attach a returning player's record to the sender or create a new identity.
            try
            {
                AcquireLock();
                var record = LoadJournal(out _);
                if (record == null) { LastError = "No local record for this round. Check a saved export for tester_id."; return null; }
                if (PruneExpired(record, true, out _)) SaveJournalSync(record);
                LastError = null;
                return record;
            }
            catch (Exception) { LastError = "Cannot read or update this round's record. Check file access and retry. If the file is damaged, look for tester_id in a saved export."; return null; }
            finally { CloseJournal(); }
        }

        /// <summary>False also aborts in-flight uploads and clears all local records for this round.</summary>
        public bool SetConsent(bool accepted)
        {
            if (!accepted)
            {
                StopUploads();
                return ClearLocalData();
            }
            if (HasConsent) return true;
            if (config == null || owner != this || !enabled) { LastError = "Configure the active client first."; return false; }
#if !UNITY_EDITOR && !UNITY_STANDALONE && !UNITY_WEBGL
            LastError = "This SDK release supports desktop and WebGL builds. This platform is not supported yet.";
            return false;
#else
            try
            {
                WaitForWriter();
                lock (writeLock) { lastWriteException = null; pendingWriteBytes = null; pendingWritePath = null; }
                int loadedPending = 0;
                if (!SessionOnly)
                {
                    AcquireLock();
                    journal = LoadJournal(out loadedPending);
                }
                journal ??= new Journal { tester_id = Guid.NewGuid().ToString("D"), build_id = config.build_id, collection_id = config.collection_id };
                pendingEventCount = loadedPending;
                if (PruneExpired(journal, true, out int removedPending))
                    pendingEventCount = Math.Max(0, pendingEventCount - removedPending);
                blocked = false;
                flushRequested = false;
                oldestUnsealedAt = -1;
                if (!SessionOnly) SaveJournalSync(journal);
                journalDirty = false;
                lastPersistTime = Time.realtimeSinceStartupAsDouble;
                HasConsent = true;
                LastError = null;
                sender = StartCoroutine(SendLoop());
                return true;
            }
            catch (Exception) { HasConsent = false; CloseJournal(); LastError = "Local storage unavailable or invalid. Collection remains disabled."; return false; }
#endif
        }

        public bool BeginRun()
        {
            if (!HasConsent || blocked) { LastError = "Collection is not active."; return false; }
            if (runId != null) { LastError = "A run is already active."; return false; }
            if (DateTimeOffset.UtcNow >= TelemetryProtocol.Closing(config))
            { LastError = "Round closing time has passed according to the local clock."; return false; }
            runId = Guid.NewGuid().ToString("D"); sessionId = Guid.NewGuid().ToString("D");
            sequence = missing = 0;
            activeSeconds = backgroundSeconds = excludedSeconds = 0;
            lastTick = Time.realtimeSinceStartupAsDouble;
            if (Emit("run_started", "{}")) return true;
            runId = null;
            return false;
        }

        public bool Checkpoint(string name)
        {
            if (config == null || Array.IndexOf(config.definition.checkpoints, name) < 0)
            { LastError = "Checkpoint is not declared in this build."; return false; }
            return Emit("checkpoint", "{\"name\":" + TelemetryProtocol.Quote(name) + "}");
        }

        public bool Track(string name, params TelemetryProperty[] properties)
        {
            if (config == null) return false;
            try { return Emit("custom_event", TelemetryProtocol.CustomData(config.definition, name, properties)); }
            catch (ArgumentException exc) { LastError = exc.Message; return false; }
        }

        public bool FinishRun(string outcome = "completed")
        {
            if (outcome != "completed" && outcome != "failed" && outcome != "abandoned")
            { LastError = "Use completed, failed, or abandoned as the outcome."; return false; }
            bool saved = Emit("run_finished", "{\"outcome\":" + TelemetryProtocol.Quote(outcome) + "}");
            // A dropped finish stays unknown. The next run always receives a new identifier.
            runId = null;
            if (saved) flushRequested = true;
            return saved;
        }

        /// <summary>Request an immediate upload flush for buffered events.</summary>
        public void FlushNow()
        {
            if (HasConsent && !blocked) flushRequested = true;
        }

        /// <summary>Synchronously persist any pending journal snapshot to disk.</summary>
        internal bool FlushStorage()
        {
            WaitForWriter();
            if (!CheckBackgroundWriteError()) return false;
            if (SessionOnly || journal == null || !journalDirty) return true;
            try
            {
                SaveJournalSync(journal);
                journalDirty = false;
                lastPersistTime = Time.realtimeSinceStartupAsDouble;
                return true;
            }
            catch (Exception)
            {
                HandlePersistFailure();
                return false;
            }
        }

        public void SetGameplayPaused(bool paused) { Tick(); gameplayPaused = paused; }
        private void OnApplicationFocus(bool value) { Tick(); focused = value; }
        private void OnApplicationPause(bool value)
        {
            Tick();
            applicationPaused = value;
            if (value && HasConsent && !SessionOnly) FlushStorage();
        }
        private void OnApplicationQuit()
        {
            if (HasConsent && !SessionOnly) FlushStorage();
        }
        private void OnDisable()
        {
            if (owner == this && HasConsent && !SessionOnly) FlushStorage();
        }
        private void Update()
        {
            if (!HasConsent) return;
            if (!CheckBackgroundWriteError()) return;
            if (runId != null) Tick();
            if (!SessionOnly && journalDirty && Time.realtimeSinceStartupAsDouble - lastPersistTime >= Mathf.Max(0.5f, persistIntervalSeconds))
                ScheduleJournalPersist();
        }
        private void Tick()
        {
            if (runId == null) return;
            double now = Time.realtimeSinceStartupAsDouble, elapsed = Math.Max(0, now - lastTick);
            lastTick = now;
            if (!focused || applicationPaused) backgroundSeconds += elapsed;
            else if (gameplayPaused) excludedSeconds += elapsed;
            else activeSeconds += elapsed;
        }

        private bool Emit(string kind, string data)
        {
            if (!HasConsent || blocked || runId == null) return false;
            if (!CheckBackgroundWriteError()) return false;
            Tick();
            if (sequence >= 19999 || activeSeconds + backgroundSeconds + excludedSeconds > 604799)
            { LastError = "Run exceeded protocol limits. Start a new run."; runId = null; return false; }
            if (PendingEvents >= MaxPending - 1)
            { missing = Math.Min(20000, missing + 1); LastError = "Local queue full; an observation was not captured."; return false; }
            if (missing > 0)
            {
                AppendEvent("capture_gap", "{\"reason\":\"queue_full\",\"missing_events\":" + missing + "}");
                missing = 0;
            }
            string payload = TelemetryProtocol.Event(sequence + 1, kind, data, (long)Math.Round(activeSeconds * 1000), (long)Math.Round(backgroundSeconds * 1000), (long)Math.Round(excludedSeconds * 1000));
            if (Encoding.UTF8.GetByteCount(payload) > 2048) { missing++; LastError = "Event exceeds the protocol size limit."; return false; }
            AppendPayload(payload);
            return true;
        }

        private void AppendEvent(string kind, string data)
        {
            AppendPayload(TelemetryProtocol.Event(sequence + 1, kind, data, (long)Math.Round(activeSeconds * 1000), (long)Math.Round(backgroundSeconds * 1000), (long)Math.Round(excludedSeconds * 1000)));
        }
        private void AppendPayload(string payload)
        {
            sequence++;
            PendingBatch last = journal.pending.Count == 0 ? null : journal.pending[journal.pending.Count - 1];
            if (last == null || last.sealed_batch || last.run_id != runId || last.session_id != sessionId || last.events.Count >= 16)
            {
                last = new PendingBatch { batch_id = Guid.NewGuid().ToString("D"), run_id = runId, session_id = sessionId, created_unix = DateTimeOffset.UtcNow.ToUnixTimeSeconds() };
                journal.pending.Add(last);
                if (journal.pending.Count == 1) oldestUnsealedAt = Time.realtimeSinceStartupAsDouble;
            }
            last.events.Add(payload);
            pendingEventCount++;
            if (journal.history.Count == MaxHistory) { journal.history.RemoveAt(0); journal.history_omitted++; }
            journal.history.Add(new LocalEvent { run_id = runId, session_id = sessionId, payload = payload, created_unix = DateTimeOffset.UtcNow.ToUnixTimeSeconds() });
            journalDirty = true;
        }

        private void AcquireLock()
        {
            Directory.CreateDirectory(Application.persistentDataPath);
            if (storageLock == null) storageLock = new FileStream(storage + ".lock", FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        }
        private void CloseJournal()
        {
            journal = null;
            pendingEventCount = 0;
            journalDirty = false;
            flushRequested = false;
            oldestUnsealedAt = -1;
            storageLock?.Dispose();
            storageLock = null;
        }
        private Journal LoadJournal(out int count)
        {
            count = 0;
            try { if (new FileInfo(storage).Length > MaxDiskBytes) throw new IOException("Journal too large."); }
            catch (FileNotFoundException) { return null; }
            var value = JsonUtility.FromJson<Journal>(File.ReadAllText(storage, Encoding.UTF8));
            if (value == null || value.format_version != 1 || value.build_id != config.build_id || value.collection_id != config.collection_id
                || !TelemetryProtocol.IsId(value.tester_id) || value.pending == null || value.history == null || value.history.Count > MaxHistory || value.history_omitted < 0)
                throw new IOException("Invalid journal.");
            foreach (var item in value.history)
                if (item == null || !TelemetryProtocol.IsId(item.run_id) || !TelemetryProtocol.IsId(item.session_id)
                    || !TelemetryProtocol.IsStoredEvent(item.payload)) throw new IOException("Invalid local observation.");
            foreach (var batch in value.pending)
            {
                if (batch == null || !TelemetryProtocol.IsId(batch.batch_id) || !TelemetryProtocol.IsId(batch.run_id) || !TelemetryProtocol.IsId(batch.session_id)
                    || batch.events == null || batch.events.Count == 0 || batch.events.Count > 16) throw new IOException("Invalid queued batch.");
                count += batch.events.Count;
                foreach (string payload in batch.events)
                    if (!TelemetryProtocol.IsStoredEvent(payload)) throw new IOException("Invalid queued observation.");
                // Recovered batches are immutable, including those whose receipt was lost.
                batch.sealed_batch = true;
            }
            if (count > MaxPending) throw new IOException("Queue too large.");
            return value;
        }
        private static bool PruneExpired(Journal record, bool includePending, out int removedPendingEvents)
        {
            long cutoff = DateTimeOffset.UtcNow.AddDays(-7).ToUnixTimeSeconds();
            int removed = record.history.RemoveAll(item => item.created_unix < cutoff);
            record.history_omitted = checked(record.history_omitted + removed);
            removedPendingEvents = 0;
            if (includePending)
            {
                for (int i = record.pending.Count - 1; i >= 0; i--)
                {
                    if (record.pending[i].created_unix < cutoff)
                    {
                        removedPendingEvents += record.pending[i].events.Count;
                        record.pending.RemoveAt(i);
                        removed++;
                    }
                }
            }
            return removed > 0;
        }

        private byte[] SerializeJournal(Journal record)
        {
            string json = JsonUtility.ToJson(record);
            byte[] bytes = Encoding.UTF8.GetBytes(json);
            if (bytes.Length > MaxDiskBytes) throw new IOException("Journal too large.");
            return bytes;
        }

        private static void WriteJournalBytes(string path, byte[] bytes)
        {
            string temporary = path + ".tmp";
            using (var file = new FileStream(temporary, FileMode.Create, FileAccess.Write, FileShare.None))
            {
                file.Write(bytes, 0, bytes.Length);
                file.Flush(true);
            }
            if (File.Exists(path)) File.Replace(temporary, path, null);
            else File.Move(temporary, path);
        }

        private void SaveJournalSync(Journal record)
        {
            WriteJournalBytes(storage, SerializeJournal(record));
        }

        private bool ScheduleJournalPersist()
        {
            if (!CheckBackgroundWriteError()) return false;
            // The event, queue and history caps also bound WebGL's in-memory journal.
            if (SessionOnly || journal == null) { journalDirty = false; return true; }
            byte[] bytes;
            try { bytes = SerializeJournal(journal); }
            catch (Exception) { HandlePersistFailure(); return false; }
            journalDirty = false;
            lastPersistTime = Time.realtimeSinceStartupAsDouble;
#if UNITY_WEBGL && !UNITY_EDITOR
            return true;
#else
            lock (writeLock)
            {
                pendingWritePath = storage;
                pendingWriteBytes = bytes;
                if (writerTask == null || writerTask.IsCompleted)
                    writerTask = Task.Run(WriteWorkerLoop);
            }
            return true;
#endif
        }

        private void WriteWorkerLoop()
        {
            while (true)
            {
                string target;
                byte[] bytes;
                lock (writeLock)
                {
                    if (pendingWriteBytes == null || lastWriteException != null) return;
                    target = pendingWritePath;
                    bytes = pendingWriteBytes;
                    pendingWriteBytes = null;
                }
                try
                {
                    WriteJournalBytes(target, bytes);
                }
                catch (Exception exc)
                {
                    lock (writeLock)
                    {
                        lastWriteException = exc;
                        pendingWriteBytes = null;
                    }
                    return;
                }
            }
        }

        private void WaitForWriter()
        {
            Task active;
            lock (writeLock) { active = writerTask; }
            if (active != null && !active.IsCompleted)
            {
                try { active.GetAwaiter().GetResult(); }
                catch (Exception) { }
            }
        }

        private bool CheckBackgroundWriteError()
        {
            Exception failed;
            lock (writeLock)
            {
                failed = lastWriteException;
                lastWriteException = null;
            }
            if (failed == null) return true;
            HandlePersistFailure();
            return false;
        }

        private void HandlePersistFailure()
        {
            StopUploads();
            WaitForWriter();
            CloseJournal();
            LastError = "Local save failed. Collection stopped. Existing records were preserved.";
        }

        private void StopUploads()
        {
            HasConsent = false;
            runId = null;
            request?.Abort();
            request = null;
            if (sender != null) StopCoroutine(sender);
            sender = null;
        }
        private bool ClearLocalData()
        {
            WaitForWriter();
            lock (writeLock) { lastWriteException = null; pendingWriteBytes = null; pendingWritePath = null; }
            try
            {
                if (!SessionOnly && config != null) { AcquireLock(); File.Delete(storage); File.Delete(storage + ".tmp"); }
                LastError = null;
                return true;
            }
            catch (Exception) { LastError = "Could not clear local records. Collection is stopped; retry after resolving storage access."; return false; }
            finally { CloseJournal(); }
        }

#if UNITY_WEBGL && !UNITY_EDITOR
        [System.Runtime.InteropServices.DllImport("__Internal")]
        private static extern int PlaytestLab_Download(string json);
#endif

        /// <summary>Use from a private player control. Returns a path or browser download notice.</summary>
        public string ExportRecord()
        {
            if (SessionOnly) return ExportLocal(null) ? "Download requested. Check your browser downloads." : LastError;
            string path = Path.Combine(Application.persistentDataPath, "playtest-export-" + Guid.NewGuid().ToString("N") + ".json");
            return ExportLocal(path) ? "Export saved to " + path : LastError;
        }

        /// <summary>On player request, write a new file. WebGL ignores path and requests a browser download.</summary>
        public bool ExportLocal(string path)
        {
            var record = ReadLocalRecord();
            if (record == null) return false;
            // The sender may be waiting for a receipt for the first pending batch.
            if (HasConsent || SessionOnly) PruneExpired(record, false, out _);
            if (record.history.Count == 0)
            {
                LastError = record.history_omitted > 0
                    ? "Local observations expired after seven days. You can still request your deletion ID."
                    : "No observations to export yet. You can still request your deletion ID.";
                return false;
            }
            try
            {
                var batches = new List<string>();
                foreach (var item in record.history)
                {
                    var batch = new PendingBatch { batch_id = Guid.NewGuid().ToString("D"), run_id = item.run_id, session_id = item.session_id };
                    batch.events.Add(item.payload);
                    batches.Add(TelemetryProtocol.Batch(config, batch, record.tester_id));
                }
                string json = "{\"format_version\":1,\"configuration\":" + TelemetryProtocol.ConfigurationJson(config)
                    + ",\"history_omitted\":" + record.history_omitted + ",\"batches\":[" + string.Join(",", batches) + "]}";
#if UNITY_WEBGL && !UNITY_EDITOR
                if (PlaytestLab_Download(json) == 0) { LastError = "Download unavailable. Check browser settings."; return false; }
#else
                using (var file = new StreamWriter(new FileStream(path, FileMode.CreateNew, FileAccess.Write), new UTF8Encoding(false))) file.Write(json);
#endif
                if (!blocked) LastError = null;
                return true;
            }
            catch (Exception) { LastError = "Export failed. Choose a new writable file path."; return false; }
        }

        private IEnumerator SendLoop()
        {
            int backoff = 5;
            while (HasConsent && !blocked)
            {
                if (!CheckBackgroundWriteError()) yield break;
                if (PruneExpired(journal, true, out int removedPending))
                {
                    pendingEventCount = Math.Max(0, pendingEventCount - removedPending);
                    journalDirty = true;
                }
                if (journal.pending.Count == 0)
                {
                    flushRequested = false;
                    oldestUnsealedAt = -1;
                    yield return new WaitForSecondsRealtime(0.25f);
                    continue;
                }
                var batch = journal.pending[0];
                int maxBatchEvents = Mathf.Clamp(flushEventCount, 1, 16);
                float maxBatchWait = Mathf.Max(0.5f, flushIntervalSeconds);
                double now = Time.realtimeSinceStartupAsDouble;
                if (!batch.sealed_batch && oldestUnsealedAt < 0) oldestUnsealedAt = now;
                bool ready = batch.sealed_batch
                    || journal.pending.Count > 1
                    || batch.events.Count >= maxBatchEvents
                    || flushRequested
                    || now - oldestUnsealedAt >= maxBatchWait;
                if (!ready)
                {
                    yield return new WaitForSecondsRealtime(0.25f);
                    continue;
                }
                batch.sealed_batch = true;
                journalDirty = true;
                if (journal.pending.Count == 1) flushRequested = false;
                if (!ScheduleJournalPersist()) yield break;
                string body = TelemetryProtocol.Batch(config, batch, journal.tester_id);
                using (var upload = new UnityWebRequest(config.server_url.TrimEnd('/') + "/api/playtests/v1/batches/", "POST"))
                {
                    request = upload;
                    upload.uploadHandler = new UploadHandlerRaw(Encoding.UTF8.GetBytes(body));
                    upload.downloadHandler = new DownloadHandlerBuffer();
                    upload.timeout = 15;
                    upload.redirectLimit = 0;
                    upload.SetRequestHeader("Content-Type", "application/json");
                    yield return upload.SendWebRequest();
                    request = null;
                    if (!HasConsent) yield break;
                    long status = upload.responseCode;
                    string errorCode = null;
                    if (status != 200 && status != 201 && upload.downloadHandler?.data != null && upload.downloadHandler.data.Length <= 16384)
                        errorCode = TelemetryProtocol.ParseErrorCode(upload.downloadHandler.text);
                    if (status == 200 || status == 201)
                    {
                        Receipt receipt = null;
                        try { if (upload.downloadHandler.data.Length <= 16384) receipt = JsonUtility.FromJson<Receipt>(upload.downloadHandler.text); } catch (ArgumentException) { }
                        if (receipt == null || receipt.batch_id != batch.batch_id || !TelemetryProtocol.IsId(receipt.receipt_id)
                            || receipt.accepted_events < 0 || receipt.accepted_events > batch.events.Count)
                        { blocked = true; LastError = "Invalid receipt. Local records preserved for inspection."; yield break; }
                        journal.pending.RemoveAt(0);
                        pendingEventCount = Math.Max(0, pendingEventCount - batch.events.Count);
                        oldestUnsealedAt = journal.pending.Count > 0 && !journal.pending[0].sealed_batch
                            ? Time.realtimeSinceStartupAsDouble : -1;
                        journalDirty = true;
                        if (!ScheduleJournalPersist()) yield break;
                        backoff = 5;
                        LastError = null;
                    }
                    else if (status == 413 && batch.events.Count > 1)
                    {
                        int midpoint = batch.events.Count / 2;
                        var right = new PendingBatch { batch_id = Guid.NewGuid().ToString("D"), run_id = batch.run_id, session_id = batch.session_id,
                            created_unix = batch.created_unix, sealed_batch = true, events = batch.events.GetRange(midpoint, batch.events.Count - midpoint) };
                        batch.events.RemoveRange(midpoint, batch.events.Count - midpoint);
                        batch.batch_id = Guid.NewGuid().ToString("D");
                        journal.pending.Insert(1, right);
                        journalDirty = true;
                        if (!ScheduleJournalPersist()) yield break;
                    }
                    else if (status == 410)
                    {
                        HasConsent = false; runId = null; sender = null;
                        if (errorCode == "tester_erased")
                        {
                            if (ClearLocalData()) LastError = "Tester data was erased. Uploads stopped and local records cleared.";
                        }
                        else
                        {
                            WaitForWriter();
                            if (!SessionOnly) CloseJournal();
                            string reason = errorCode == "collection_closed" ? "The round is closed."
                                : errorCode == "run_expired" ? "This run expired." : "The server stopped accepting uploads (HTTP 410).";
                            LastError = reason + " Uploads stopped. You can still export or request deletion.";
                        }
                        yield break;
                    }
                    else if (status == 0 || status == 408 || status == 429 || status >= 500)
                    {
                        int wait = backoff;
                        if (int.TryParse(upload.GetResponseHeader("Retry-After"), out int retry)) wait = Math.Max(wait, Math.Min(86400, Math.Max(1, retry)));
                        LastError = TelemetryProtocol.DescribeUploadError(status, errorCode, retryable: true);
                        backoff = Math.Min(300, backoff * 2);
                        yield return new WaitForSecondsRealtime(wait);
                    }
                    else
                    {
                        blocked = true;
                        LastError = TelemetryProtocol.DescribeUploadError(status, errorCode, retryable: false);
                    }
                }
            }
        }
        private void OnDestroy()
        {
            if (owner != this) return;
            if (HasConsent && !SessionOnly) FlushStorage();
            StopUploads();
            WaitForWriter();
            CloseJournal();
            owner = null;
        }
    }
}
