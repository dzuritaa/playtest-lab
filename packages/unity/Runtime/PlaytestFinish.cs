using UnityEngine;

namespace PlaytestLab
{
    public enum PlaytestOutcome { Completed, Failed, Abandoned }

    [DisallowMultipleComponent]
    public sealed class PlaytestFinish : MonoBehaviour
    {
        public PlaytestClient client;
        public PlaytestOutcome outcome = PlaytestOutcome.Completed;
        [Tooltip("Finish the active run when the object becomes active. Leave off for UnityEvents.")]
        public bool onEnable;

        private void OnEnable() { if (onEnable) Finish(); }

        public void Finish()
        {
            if (client == null || !client.HasConsent) return;
            string value = outcome == PlaytestOutcome.Failed ? "failed"
                : outcome == PlaytestOutcome.Abandoned ? "abandoned" : "completed";
            client.FinishRun(value);
        }
    }
}
