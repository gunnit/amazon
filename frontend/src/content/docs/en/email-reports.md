# Email reports

## Check the service

Open **Settings → Notifications → Recheck email service**. The check sends no messages. Sender verification does not establish delivery to a recipient.

- **Access denied**. Ask an administrator to verify the service’s SendGrid key and Mail Send permission. Replace revoked keys in server configuration.
- **Unverified sender**. Verify the sender or its domain in the matching SendGrid account.
- **Credits exhausted**. Check the sending plan and renewal date.
- **Check unavailable**. Some keys allow sending without access to account settings. Ask an administrator to check the permissions.

## Schedule a report

In **Performance → Export**, review accounts, period, language, time zone and recipients. Check that the schedule is active and the report worker is available. Review the last run before retrying.

Daily summaries and alerts use separate personal preferences and rules. Their delivery is independent of report schedules.

## When a message is missing

Check the recipients and spam folder. For accepted messages, ask an administrator to check delivery with the provider. If the service is unavailable, open **Alerts** directly and download files from **Performance**. Password reset emails can also be affected. Contact your administrator if you need access.
