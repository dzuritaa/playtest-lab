# Player invitations and post-game feedback

A maintainer or operator can publish one link per open human `standard-1` round. Start from the round’s connection page. Use the host configured in `PUBLIC_BASE_URL` over HTTPS for external players. Local-only workspaces and synthetic rounds cannot publish invitations.

1. Open the round and enable uploads. If the round has a browser origin, the operator must include it in `PLAYTESTS_ALLOWED_ORIGINS`.
2. Write a short player goal, duration in minutes (1–240) and instructions. The page uses the game and studio from the round’s published data label. The private design question and player profile stay out of the invitation. The interface follows the browser’s English or Spanish preference. Write the player-facing content in the language of your group.
3. Choose one destination. An external HTTPS link opens in a new tab and shows its host. For a hosted ZIP, enable hosting for the project, upload the archive and explicitly select the hosted build. Uploading a ZIP alone leaves an external invitation unchanged. Only distribute builds you have permission to share.
4. Optionally add a noninterlaced 8-bit RGB, RGBA or indexed PNG up to 512 KiB and 1920 × 1080 pixels. The server drops ancillary chunks, including EXIF and text. Keep essential instructions in the text fields.
5. Create the link, preview it and copy the full address. Anyone with the link can forward it. Previewing the page does not generate a tester or survey answer. Submitting the survey from the preview counts as a real response.

## Closing or replacing a link

The signed link contains a fresh random key. The invitation, cover, survey and hosted download share the same availability checks. Pausing uploads temporarily disables access. Closing the round ends access immediately, including during the late-upload window. Revoking the invitation permanently disables the key and removes the cover. To change the public text or destination, revoke and publish again. Existing survey totals stay with the round.

Revoking an invitation leaves the round’s collection settings, the separate data label and any third-party game page unchanged. Remove hosted archives separately. Files already downloaded remain with their recipients. Suppress access logs for `/jugar/` at every proxy and keep tokens out of analytics and support tickets.

## Survey privacy and interpretation

Players can play without submitting the survey. In-game telemetry has its own consent flow. The survey requires explicit opt-in to two fixed-choice questions about enjoyment and obstacles. It accepts no free-text comments and works independently of the round’s comment policy.

Only per-option totals are saved with the project. There is no row for an answer, no pairing of the two responses and no link to an account, tester, run, IP address or device. Counts remain after telemetry expiry. Individual answers cannot be retrieved or deleted. Project members can see totals in the private round view, independent of gameplay filters. Small groups and changes in totals may still let someone infer a response.

The form uses Django’s CSRF cookie. A separate, constant `survey_done=1` cookie scoped to this link until scheduled close discourages repeat submissions from the same browser. Clearing cookies, using another browser or following a replacement link can allow another response. Report the number of responses. The number of unique players is unknown. Each round allows 60 survey submission attempts per minute and 10,000 accepted answers in total. These limits are independent of the number of participants who opt into telemetry.

## Private ZIP storage

Prefer an external HTTPS game page for the first study. The operator may enable **allow hosted ZIP downloads** on a trusted Playtest Lab project in Django admin. Production Compose mounts the persistent `builds` volume at `/app/private-builds` for the web service. On other hosts, set `PLAYTESTS_BUILD_ROOT` to a private writable directory outside static and media roots. All web workers must see the same files. Do not map this directory to a public route.

A maintainer can upload one desktop ZIP per open round, up to 256 MiB each and 1 GiB per project. The server checks the archive directory, rejects unsafe paths, encrypted entries and links, and limits declared contents to 20,000 entries and 2 GiB. It never unpacks or runs the build. These checks cannot detect malicious executables. Review the build and the distributor before enabling this feature.

Use **Manage hosted ZIP** to delete a file, including after closing a round. Revoke an active hosted link first. To replace a file, delete it, upload the replacement and create a new invitation. Disabling hosting disables downloads but keeps the files. Scheduled maintenance also deletes hosted ZIPs for rounds closed, revoked or expired for more than 30 days. The operator must still plan disk capacity and backups separately from telemetry retention.
