# Webex Calling CDR export

This example exports a historical snapshot from the Webex Calling Detailed Call History (CDR Feed) API. It writes UTF-8 JSON Lines (JSONL), with one CDR object on each line.

## Before you run it

- Use Python 3.9 or later. The script uses the Python standard library.
- Supply your existing Webex access token in the `APP_ACCESS` environment variable without the `Bearer` prefix. The token needs `spark-admin:calling_cdr_read` for the organization you want to query. For user-based access, the authenticating user needs the **Webex Calling Detailed Call History API access** permission in Control Hub. The script does not retrieve or refresh tokens.
- Choose the organization's Calling data region. Use `us` for United States or Canada, `eu` for EU or EUN, `in` for India, or `au` for Australia. This example targets commercial regions.
- Store the output in a private directory on a local filesystem. CDRs can include phone numbers and other sensitive data. On Windows, the output inherits the directory's access controls.

## Set the token and export a period

If your approved token workflow has already set `APP_ACCESS`, use that session. To enter the token without putting it in a command or shell history, use one of the following prompts.

PowerShell 7.2 or later

```powershell
$env:APP_ACCESS = Read-Host -Prompt "Webex access token" -MaskInput
```

Bash

```bash
read -rsp 'Webex access token: ' APP_ACCESS
printf '\n'
export APP_ACCESS
```

From the directory containing `export_cdr.py`, run the following in the same shell. Replace the region and timestamps with your own values. The timestamps below illustrate the format. Use a period within the previous 30 days and end it at least five minutes before the current time.

```text
python export_cdr.py --region eu --start 2026-12-14T00:00:00Z --end 2026-12-15T00:00:00Z --output cdr-2026-12-14.jsonl
```

- Omit `--locations` for all locations accessible to the token. To filter, add `--locations "London,Paris"`, using up to ten comma-separated Control Hub location names.
- Use timestamps with `Z` for UTC or an explicit offset, such as `+01:00`. The script converts them to UTC. Fractional seconds are optional and support up to three decimal places.
- The exporter requests consecutive windows of at most 12 hours and follows each window's pagination. Requests are paced, so a multi-window or multi-page export can take several minutes. Other consumers can share the API quota. Transient errors are retried within limits. If the token expires, obtain a fresh token through your usual process and run the export again with a new output name.

## Read and protect the results

- The final filename appears only after the export completes. On failure or interruption, an existing `<output>.partial` file may contain an incomplete export. The script refuses to overwrite either file. To retry, choose a new output name and review or remove the old partial file according to your retention policy.
- Use an existing directory. On POSIX systems, the filesystem must support hard links for the final no-overwrite step. On Windows, the final step uses a same-directory rename. Keep the output directory and partial files private.
- CDR Feed uses the CDR start time for historical queries. An export can miss calls that have not yet been processed, including long calls that began before the end of the requested period. Boundary or repeat queries can return duplicate records. If you need to reconcile records, use the CDR `Report ID` when present. For continuous collection with late record handling, see Cisco's guidance on CDR Stream.
- The example was checked with synthetic responses. Review it with your organization’s requirements before relying on it for reporting.

## Webex references

- [Detailed Call History (CDR Feed) API](https://developer.webex.com/calling/docs/api/v1/reports-detailed-call-history)
- [Calling API guide and CDR authentication](https://developer.webex.com/calling/docs/api/guides/call-control)
- [CDR Feed and CDR Stream behavior](https://developer.webex.com/blog/understanding-the-webex-calling-cdr-apis)
- [Webex Developer API changelog](https://developer.webex.com/docs/api/changelog)
