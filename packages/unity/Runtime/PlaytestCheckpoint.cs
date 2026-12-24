using UnityEngine;

namespace PlaytestLab
{
    [DisallowMultipleComponent]
    public sealed class PlaytestCheckpoint : MonoBehaviour
    {
        public PlaytestClient client;
        public string checkpoint;
        [Tooltip("Record when the object becomes active during a shared run. Leave off for UnityEvents.")]
        public bool onEnable;

        private void OnEnable() { if (onEnable) Reach(); }

        public void Reach()
        {
            if (client != null && client.HasConsent) client.Checkpoint(checkpoint);
        }
    }
}
