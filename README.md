# fleet-code-releases

## Daily T3 Code release check

The workflow runs at 06:23 UTC on GitHub-hosted Linux. It checks the latest official
stable T3 Code release. When the release is absent from Fleet Code's history, the
workflow opens a public issue assigned to the repository owner and writes the version
and conflicting-file counts to the run summary. GitHub delivers assignment
notifications according to the owner's notification settings.

The report gives the initial Git count and, when available, the count after applying
Fleet Code's standing merge decisions. The count is an estimate of merge work.
The check runs without dependency installs, builds, tests, or model calls.

If the check fails after selecting a release, the workflow opens a failure notice
with a link to the run. Later runs retry that release while it remains the latest
stable release. Repeated failures leave the same issue in place. When the check
succeeds and the release needs review, the workflow posts a comment, reopens the
notice if it was closed, and updates it with the conflict counts. If the release
is already integrated, the workflow updates and closes the notice.

If the private source fetch fails, check whether the read-only token stored in the
repository's `M3CODE_READ_TOKEN` Actions secret has expired. Replace an expired
token with one that has read-only contents access to the private Fleet Code source,
then use **Run workflow** on the default branch to retry immediately.

Keep the bot's issue, title, and body as the report record. Closing a completed
report preserves that record. GitHub may disable a public repository's scheduled
workflows after 60 days without repository activity. If this happens, open
**Actions → Check for a T3 Code release** and choose **Enable workflow**. Use **Run
workflow** on the default branch to check immediately.
