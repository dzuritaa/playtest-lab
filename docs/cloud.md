# Optional self-service studios

Use this mode only when the operator is prepared to host external studies. It enables public registration at `/accounts/signup/`. The default installation keeps registration off and leaves human round activation with the operator.

## Enable registration

1. Follow the [deployment guide](../deploy/README.md) with PostgreSQL, a dedicated public HTTPS origin, a private database, a fresh Django secret, secure cookies and an edge proxy that overwrites forwarded headers. Apply the per-IP limits for signup, verification and login in the [Nginx example](../deploy/nginx.conf). Keep debug off.
2. Configure these variables alongside the normal production settings. Use your own monitored deletion contact and SMTP sender. Supply credentials through the deployment's secret store when your relay requires authentication.

   ```dotenv
   DJANGO_ALLOWED_HOSTS=lab.example.com
   PUBLIC_BASE_URL=https://lab.example.com
   PLAYTESTS_OPERATOR_NAME=Example Lab
   PLAYTESTS_OPERATOR_CONTACT=mailto:privacy@example.com
   PLAYTESTS_CLOUD_ENABLED=true
   PLAYTESTS_CLOUD_MAX_PROJECTS=3
   PLAYTESTS_CLOUD_MAX_PARTICIPANTS=100
   EMAIL_HOST=smtp.example.com
   EMAIL_PORT=587
   EMAIL_USE_TLS=true
   EMAIL_USE_SSL=false
   DEFAULT_FROM_EMAIL=playtests@example.com
   ```

   For authenticated SMTP set `EMAIL_HOST_USER` and `EMAIL_HOST_PASSWORD`. For implicit TLS use port 465, `EMAIL_USE_SSL=true` and `EMAIL_USE_TLS=false`. Startup requires exactly one transport encryption mode, a sender address, a host and a valid port. Startup checks do not verify delivery.
3. Apply migrations and start `playtest_maintenance --loop` or schedule `--once`. Run `python manage.py check --deploy --database default` and `python manage.py playtest_status --check`. Keep `MAINTENANCE_MAX_AGE_MINUTES` positive. Set `PLAYTESTS_COLLECTION_ENABLED=true` separately when ready to accept uploads.
4. Test registration with your own mailbox before inviting studios. Enter the verification code in the same browser within 10 minutes. Supply a password, studio name and first game title. The verified account opens the first build setup screen. Use the lowercase address to sign in later. For existing accounts, contact the operator.

The registration service sends at most one code per address and 20 total per minute. It accepts five verification attempts per challenge per minute. Pending sessions hold the email and a keyed digest. Each Cloud maintenance cycle removes up to 2,000 expired Django sessions in four batches, including expired logins. Active sessions are preserved. Studio account records are separate from tester telemetry and persist until the operator removes the account.

## Run an external playtest

The owner can create games only within the new studio. Each game grants its creator an active maintainer membership. Operators manage memberships and access. Studio ownership alone grants no telemetry access. Archive and disabled projects still count toward the studio limit.

1. Confirm uploads in a synthetic round. Create a separate round for human playtesters and choose its participant limit. The studio and game names appear on the public data label.
2. A maintainer of a Cloud project can enable or resume uploads in the dashboard after reviewing the current data label and confirming that sharing is optional and can be stopped. Opening requires a working retention check, enabled collection and project, a scheduled close, and an allowed browser origin when applicable. A changed draft label requires fresh confirmation. If the frozen operator identity or server address becomes outdated, create a new round. API tokens cannot open or resume human rounds.
3. Distribute the final configuration and [invite players](invitations.md). Check the connection panel for the number of participants sharing telemetry. The games page shows daily UTC and retained event and byte usage per project. Operators can adjust [project budgets](ingestion.md).

Each distinct retained tester ID occupies one slot per round. A second run by the same tester uses the existing slot. Different installations may use different IDs. Opening fixes the round limit. A lower active server maximum further restricts new admissions. At capacity, a new tester receives `429 quota_exceeded` and the batch rolls back. Removing the tester through the operator's purge process releases the slot. The cap does not count page visits, downloads or survey responses and cannot establish a person's identity.

Set `PLAYTESTS_CLOUD_ENABLED=false` and restart to stop signup, self-service game creation and maintainer activation of human rounds. Existing accounts, project memberships and stored round limits remain. Pause or revoke rounds separately to stop uploads. If disabling Cloud permanently, schedule Django's `clearsessions` for expired login sessions.

## Upgrade and rollback

Back up the database and any private builds, then apply `playtests.0013_cloud_workspace` before starting the new code. Existing managed projects keep operator-controlled activation. No telemetry rebuild is required. Confirm registration, the final configuration, opt-out, a test upload, invitation revocation and the backup restore process before inviting players.

Django's deployment checks warn about HSTS subdomains and preload with the default configuration. Set `DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS=true` only if every affected subdomain will always support HTTPS. Set `DJANGO_SECURE_HSTS_PRELOAD=true` only after the domain owner approves the long-term preload commitment. Keep both off on an isolated local rehearsal.

To stop offering Cloud, disable the switch and pause any affected rounds. For a schema downgrade, stop writers and preserve the current database first. Reversing migration 0013 removes editor credentials, ownership links, invitation data, survey counts, participant caps and hosting permissions. It keeps existing accounts, projects, memberships and runs. Private archives are separate. Restore a matching backup to recover Cloud state.
