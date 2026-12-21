"""Notification service for email and alerts."""
import asyncio
import base64
import json
from html import escape
from typing import List, Optional, Dict, Any
import logging

logger = logging.getLogger(__name__)

# Actionable error states surfaced to operators and the UI (Italian copy).
EMAIL_CREDITS_EXHAUSTED = "Crediti di invio esauriti. Controlla il piano Email API su SendGrid."
EMAIL_ERROR_NOT_CONFIGURED = "Invio email non configurato: chiave SendGrid mancante sul server."


def _sender_unverified_message(from_email: str) -> str:
    return (
        f"Mittente {from_email} non verificato su SendGrid: "
        "verifica la Sender Identity sull'account SendGrid per abilitare l'invio."
    )


class NotificationService:
    """Service for sending notifications."""

    def __init__(self, sendgrid_api_key: Optional[str] = None):
        self.sendgrid_api_key = sendgrid_api_key
        # Holds the actionable reason for the most recent failed send, or None.
        self.last_error: Optional[str] = None
        # A provider-wide rejection applies to the whole batch with this key and sender.
        self.last_email_issue: Optional[str] = None

    async def send_email(
        self,
        to_emails: List[str],
        subject: str,
        html_content: str,
        from_email: Optional[str] = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
    ) -> bool:
        """Send email using SendGrid.

        On failure, ``self.last_error`` carries an actionable Italian message
        (e.g. an unverified sender) so callers can show it instead of a
        generic "failed".
        """
        self.last_error = None
        self.last_email_issue = None

        if from_email is None:
            from app.config import settings
            from_email = settings.SENDGRID_FROM_EMAIL

        if not self.sendgrid_api_key:
            logger.warning("SendGrid API key not configured")
            self.last_error = EMAIL_ERROR_NOT_CONFIGURED
            self.last_email_issue = "missing_credentials"
            return False

        try:
            from sendgrid import SendGridAPIClient
            from sendgrid.helpers.mail import Attachment, Disposition, FileContent, FileName, FileType, Mail

            message = Mail(
                from_email=from_email,
                to_emails=to_emails,
                subject=subject,
                html_content=html_content,
            )

            for attachment in attachments or []:
                encoded = base64.b64encode(attachment["content"]).decode("ascii")
                message.attachment = Attachment(
                    file_content=FileContent(encoded),
                    file_name=FileName(attachment["filename"]),
                    file_type=FileType(attachment.get("content_type") or "application/octet-stream"),
                    disposition=Disposition("attachment"),
                )

            sg = SendGridAPIClient(self.sendgrid_api_key)
            response = sg.send(message)

            if response.status_code in [200, 201, 202]:
                return True

            rejection = response
        except Exception as e:
            rejection = e

        self.last_email_issue, self.last_error = self._send_rejection(rejection, from_email)
        logger.error(
            "Failed to send email via SendGrid: email_issue=%s status=%s",
            self.last_email_issue or "send_failed", getattr(rejection, "status_code", None),
        )
        return False

    @staticmethod
    def _read_provider(resource):
        """Read only status data. A send-only key may not allow account inspection."""
        try:
            response = resource.get(timeout=2)
            if response.status_code == 200:
                return json.loads(response.body), False
            return None, response.status_code == 401
        except Exception as exc:
            # Do not log provider output, account information or credential details.
            return None, getattr(exc, "status_code", None) == 401

    @staticmethod
    def _verified_identity(sender, senders, domains):
        """A sender may be verified individually or by its exact sending domain."""
        address = sender.strip().lower()
        if not address or "@" not in address:
            return False
        domain = address.rsplit("@", 1)[1]
        rows = senders.get("results") if isinstance(senders, dict) else None
        if isinstance(rows, list) and any(
            isinstance(row, dict) and row.get("verified") is True
            and str(row.get("from_email", "")).strip().lower() == address
            for row in rows
        ):
            return True
        if isinstance(domains, list) and any(
            isinstance(row, dict) and row.get("valid") is True
            and str(row.get("domain", "")).strip().lower().rstrip(".") == domain
            for row in domains
        ):
            return True
        # A first page is not proof of absence when more results may exist.
        if not isinstance(rows, list) or not isinstance(domains, list):
            return None
        metadata = senders.get("_metadata") or {}
        if not isinstance(metadata, dict) or metadata.get("next") or len(domains) >= 20:
            return None
        return False

    @staticmethod
    def _no_send_credits(credits) -> bool:
        # Paid plans may allow overage. Never block delivery on a missing balance.
        return (isinstance(credits, dict) and credits.get("remain") == 0
                and (credits.get("total") == 0 or credits.get("reset_frequency") == "daily"))

    async def credits_exhausted(self) -> bool:
        """Check once per digest batch. Unknown balances still permit a send."""
        if not self.sendgrid_api_key:
            return False
        try:
            from sendgrid import SendGridAPIClient

            resource = SendGridAPIClient(self.sendgrid_api_key).client.user.credits
            credits, _ = await asyncio.to_thread(self._read_provider, resource)
            return self._no_send_credits(credits)
        except Exception:
            return False

    async def delivery_readiness(self, from_email: str):
        """Non-delivering checks shared by settings and scheduled reports."""
        from app.schemas.user import EmailDeliveryStatus

        verified = None
        issue = None
        if not self.sendgrid_api_key:
            issue = "missing_credentials"
        else:
            try:
                from sendgrid import SendGridAPIClient

                client = SendGridAPIClient(self.sendgrid_api_key).client
                # Check the key's mail permission separately. Restricted keys may
                # legitimately lack access to account or sender administration.
                endpoints = [client.verified_senders, client.whitelabel.domains, client.user.credits]
                scopes = getattr(client, "scopes", None)
                if scopes is not None:
                    endpoints.append(scopes)
                identity, domain, balance, *extra = await asyncio.gather(*(
                    asyncio.to_thread(self._read_provider, endpoint) for endpoint in endpoints
                ))
                scope_data = extra[0][0] if extra else None
                grants = scope_data.get("scopes") if isinstance(scope_data, dict) else None
                verified = self._verified_identity(from_email or "", identity[0], domain[0])
                if self._no_send_credits(balance[0]):
                    issue = "credits_exhausted"
                elif isinstance(grants, list) and "mail.send" not in grants:
                    issue = "access_denied"
                elif not isinstance(grants, list) and all(probe[1] for probe in (identity, domain, balance)):
                    issue = "access_denied"
                elif verified is False:
                    issue = "sender_unverified"
                elif verified is None:
                    issue = "check_unavailable"
            except Exception:
                issue = "check_unavailable"

        messages = {
            "missing_credentials": EMAIL_ERROR_NOT_CONFIGURED,
            "sender_unverified": _sender_unverified_message(from_email),
            "access_denied": "SendGrid ha rifiutato l’accesso. Controlla la chiave API e i permessi.",
            "credits_exhausted": EMAIL_CREDITS_EXHAUSTED,
            "check_unavailable": "Impossibile verificare il mittente su SendGrid. Riprova più tardi.",
            None: "Mittente verificato su SendGrid. La consegna non è stata verificata.",
        }
        status = "configured" if issue is None else "error"
        return EmailDeliveryStatus(
            status="missing_credentials" if issue == "missing_credentials" else status,
            from_email=from_email, detail=messages[issue], email_issue=issue, sender_verified=verified,
        )

    @staticmethod
    def _classify_send_error(error: Exception, from_email: str) -> str:
        """Turn a raw SendGrid exception into an actionable Italian message."""
        return NotificationService._send_rejection(error, from_email)[1]

    @staticmethod
    def _send_rejection(error, from_email: str) -> tuple[Optional[str], str]:
        """Return a batch blocker (if any) and a safe message for the individual failure."""
        status_code = getattr(error, "status_code", None)
        body = getattr(error, "body", None)
        if isinstance(body, (bytes, bytearray)):
            body = body.decode("utf-8", errors="replace")
        body_text = str(body or "").lower()

        if "maximum credits exceeded" in body_text:
            return "credits_exhausted", EMAIL_CREDITS_EXHAUSTED
        if "sender identity" in body_text or "verified sender" in body_text:
            return "sender_unverified", _sender_unverified_message(from_email)
        if status_code == 403:
            return "access_denied", "Invio non autorizzato. Controlla i permessi della chiave API su SendGrid."
        if status_code == 401 or "authorization grant" in body_text:
            return "access_denied", "Chiave SendGrid non valida o revocata: aggiorna le credenziali sul server."
        if status_code:
            return None, f"Invio email fallito (SendGrid {status_code})."
        return None, "Invio email fallito per un errore SendGrid imprevisto."

    async def send_alert(
        self,
        alert_type: str,
        message: str,
        details: Dict[str, Any],
        channels: List[str],
        emails: Optional[List[str]] = None,
        webhook_url: Optional[str] = None,
        from_email: Optional[str] = None,
    ) -> Dict[str, bool]:
        """Send alert through specified channels."""
        results = {}
        alert_label = details.get("incident_label") or details.get("incident_type") or alert_type

        if "email" in channels and emails:
            subject = f"Inthezon Alert: {alert_label}"
            html_content = self._format_alert_email(alert_label, message, details)
            results["email"] = await self.send_email(emails, subject, html_content, from_email=from_email)

        if "webhook" in channels and webhook_url:
            results["webhook"] = await self._send_webhook(webhook_url, {
                "alert_type": alert_type,
                "message": message,
                "details": details,
            })

        return results

    def _format_alert_email(
        self,
        alert_type: str,
        message: str,
        details: Dict[str, Any],
    ) -> str:
        """Format alert as HTML email."""
        details_html = self._format_detail_items(details)

        return f"""
        <html>
        <body style="font-family: Arial, sans-serif;">
            <h2 style="color: #4472C4;">Inthezon Alert: {alert_type}</h2>
            <p>{message}</p>
            <h3>Details:</h3>
            <ul>{details_html}</ul>
            <hr>
            <p style="color: #666; font-size: 12px;">
                This is an automated alert from Inthezon.
                Log in to your dashboard for more details.
            </p>
        </body>
        </html>
        """

    def _format_detail_items(self, value: Any) -> str:
        """Render nested detail data into a small HTML list."""
        if isinstance(value, dict):
            return "".join(
                f"<li><strong>{k.replace('_', ' ').title()}:</strong> {self._format_detail_value(v)}</li>"
                for k, v in value.items()
                if v not in (None, "", [])
            )
        return self._format_detail_value(value)

    def _format_detail_value(self, value: Any) -> str:
        if isinstance(value, dict):
            return f"<ul>{self._format_detail_items(value)}</ul>"
        if isinstance(value, list):
            items = "".join(f"<li>{self._format_detail_value(item)}</li>" for item in value)
            return f"<ul>{items}</ul>"
        return str(value)

    async def _send_webhook(
        self,
        url: str,
        payload: Dict[str, Any],
    ) -> bool:
        """Send webhook notification."""
        try:
            import httpx

            async with httpx.AsyncClient() as client:
                response = await client.post(
                    url,
                    json=payload,
                    timeout=30.0,
                )
                return response.status_code in [200, 201, 202, 204]

        except Exception as e:
            logger.exception(f"Failed to send webhook: {e}")
            return False

    async def send_daily_digest(
        self,
        to_email: str,
        kpis: List[Dict[str, Any]],
        alerts: List[Dict[str, Any]],
        from_email: Optional[str] = None,
    ) -> bool:
        """Render daily metrics separately for each account and report date."""
        from app.config import settings
        from app.services.export_service import format_int_eu, format_money_eu

        def percent(value):
            return f"{value:+.1f}%".replace(".", ",") if value is not None else "—"

        rows = []
        for item in kpis:
            name = escape(item["account_name"])
            day = item["date"].strftime("%d/%m/%Y")
            basis = "Vendor · spedizioni" if item["vendor"] else "Seller · ordini"
            amount = (escape(format_money_eu(item["revenue"], item["currency"]))
                      if item["revenue"] is not None and item["currency"] else "—")
            units = format_int_eu(item["units"]) if item["units"] is not None else "—"
            rows.append(f"""
                <tr><th colspan="3" style="padding: 10px; text-align: left; background-color: #edf2fa;">
                    {name} · {day} · {basis}</th></tr>
                <tr><td style="padding: 10px;">Fatturato</td>
                    <td style="padding: 10px; text-align: right;">{amount}</td>
                    <td style="padding: 10px; text-align: right;">{percent(item['revenue_change'])}</td></tr>
                <tr><td style="padding: 10px;">Unità vendute</td>
                    <td style="padding: 10px; text-align: right;">{units}</td>
                    <td style="padding: 10px; text-align: right;">{percent(item['units_change'])}</td></tr>
            """)

        alert_lines = ''.join(f'<p>- {escape(str(a.get("message", "")))}</p>' for a in alerts[:5]) or (
            '<p>Nessun avviso nelle ultime 24 ore.</p>'
        )
        html_content = f"""
        <html>
        <body style="font-family: Arial, sans-serif;">
            <h1 style="color: #4472C4;">Riepilogo giornaliero delle performance</h1>

            <h2>Indicatori principali</h2>
            <table style="border-collapse: collapse; width: 100%;">
                <tr style="background-color: #4472C4; color: white;">
                    <th style="padding: 10px; text-align: left;">Metrica</th>
                    <th style="padding: 10px; text-align: right;">Valore</th>
                    <th style="padding: 10px; text-align: right;">Variazione</th>
                </tr>
                {''.join(rows)}
            </table>
            <p>La variazione confronta la data indicata con il giorno precedente.
            Un trattino indica un dato mancante o un confronto non disponibile.</p>

            <h2>Avvisi ({len(alerts)})</h2>
            {alert_lines}

            <hr>
            <p style="color: #666; font-size: 12px;">
                Tutti i dettagli nella tua <a href="{escape(settings.APP_FRONTEND_URL)}">dashboard Inthezon</a>
            </p>
        </body>
        </html>
        """

        return await self.send_email(
            to_emails=[to_email],
            subject="Inthezon — Riepilogo giornaliero",
            html_content=html_content,
            from_email=from_email,
        )
