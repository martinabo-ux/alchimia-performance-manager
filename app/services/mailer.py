"""Invio dei report approvati al cliente (SMTP). L'invio è possibile SOLO dopo approvazione."""
from __future__ import annotations

import smtplib
from email.message import EmailMessage

from app.config import get_settings
from app.models import Report, utcnow
from app.services.render import generate_pdf


class SendError(RuntimeError):
    pass


def send_report(rep: Report, recipients: list[str]) -> None:
    s = get_settings()
    if rep.status != "approved":
        raise SendError("Il report deve essere approvato prima dell'invio.")
    if not recipients:
        raise SendError("Nessun destinatario configurato per il cliente.")
    if not s.smtp_host:
        raise SendError("SMTP non configurato: scarica il PDF e invialo manualmente, poi segnalo come inviato.")
    pdf = generate_pdf(rep)
    msg = EmailMessage()
    msg["Subject"] = rep.title
    msg["From"] = s.smtp_from or s.smtp_user
    msg["To"] = ", ".join(recipients)
    msg.set_content(f"Gentile cliente,\n\nin allegato il report «{rep.title}».\n\nUn saluto,\n{s.agency_name}")
    msg.add_attachment(pdf.read_bytes(), maintype="application", subtype="pdf", filename=pdf.name)
    with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=30) as smtp:
        if s.smtp_starttls:
            smtp.starttls()
        if s.smtp_user:
            smtp.login(s.smtp_user, s.smtp_password)
        smtp.send_message(msg)
    rep.status = "sent"
    rep.sent_at = utcnow()
    rep.sent_to = ", ".join(recipients)
