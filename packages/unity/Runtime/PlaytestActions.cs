using UnityEngine;
using UnityEngine.Events;

namespace PlaytestLab
{
    /// <summary>Inspector bindings for games that already use buttons or UnityEvents.</summary>
    [DisallowMultipleComponent, RequireComponent(typeof(PlaytestClient))]
    public sealed class PlaytestActions : MonoBehaviour
    {
        [Tooltip("Connect to a private text label. May display a local export path or deletion ID on request.")]
        public UnityEvent<string> message = new UnityEvent<string>();
        private PlaytestClient client;

        private void Awake() => client = GetComponent<PlaytestClient>();

        // Only bind this to the player's explicit opt-in button.
        public void ShareAndStart()
        {
            if (!client.SetConsent(true)) message.Invoke(client.LastError);
            else StartNextRun();
        }

        public void StartNextRun()
        {
            if (client.HasConsent)
                message.Invoke(client.BeginRun() ? "Sharing enabled." : client.LastError);
        }

        public void Checkpoint(string name)
        {
            if (client.HasConsent && !client.Checkpoint(name))
                message.Invoke(client.LastError ?? "Start a run before recording checkpoints.");
        }

        public void CompleteRun()
        {
            if (client.HasConsent && !client.FinishRun())
                message.Invoke(client.LastError ?? "No active run to finish.");
        }

        public void StopSharingAndClear() =>
            message.Invoke(client.SetConsent(false) ? "Sharing off. Local records cleared." : client.LastError);

        public void ExportRecord() => message.Invoke(client.ExportRecord());
        public void ShowDeletionId() => message.Invoke(client.GetDeletionId() ?? client.LastError);
        public void HideMessage() => message.Invoke("");
    }
}
