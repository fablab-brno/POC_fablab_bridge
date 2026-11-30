"""
Opt-out from the reminder emails (stories/reminders.py): people after a Tour and new Fabman accounts without a paid
membership. Many Tour visitors have no Fabman account, so the opt-out lives in Postgres, keyed by a SHA-256 of the
e-mail address - the table never holds the address itself. One opt-out stops every reminder series.
"""
import hashlib
import hmac
import traceback

import psycopg2
from flask import Request, Response

from application.configs.config import DATABASE_URL, FLASK_SECRET_KEY
from application.services.api_functions import opt_out_page

TABLE = """CREATE TABLE IF NOT EXISTS reminder_opt_outs (
    email_hash TEXT PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
)"""


def email_hash(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def reminders_opt_out_signature(hashed: str) -> str:
    """
    Signs the opt-out link, so nobody can switch the emails off for someone else. The scheduler signs with the
    same SECRET_KEY.
    """
    return hmac.new(FLASK_SECRET_KEY.encode(), f'reminders-opt-out:{hashed}'.encode(), hashlib.sha256).hexdigest()[:32]


def save_opt_out(hashed: str) -> None:
    with psycopg2.connect(DATABASE_URL) as conn, conn.cursor() as cur:
        cur.execute(TABLE)
        cur.execute("INSERT INTO reminder_opt_outs (email_hash) VALUES (%s) ON CONFLICT DO NOTHING", (hashed,))


def reminders_opt_out_fn(request: Request) -> Response:
    """
    GET only asks (mail scanners open links), POST switches the reminders off.
    """
    hashed = request.args.get("h", "")

    if len(hashed) != 64 or not hmac.compare_digest(request.args.get("sig", ""), reminders_opt_out_signature(hashed)):
        return Response(opt_out_page("Odkaz nefunguje / Link not valid",
                                     "<p>Napiš nám prosím na info@fablabbrno.cz. / "
                                     "Please write to info@fablabbrno.cz instead.</p>"),
                        400, mimetype="text/html")

    if request.method == "GET":
        return Response(opt_out_page(
            "Nechceš dostávat připomínky z FabLabu?",
            "<p>Přestaneme ti posílat e-maily o tom, jak začít ve FabLabu a jak se stát členem.</p>"
            "<p>We will stop sending you emails about getting started at FabLab and becoming a member.</p>",
            button=True), 200, mimetype="text/html")

    try:
        save_opt_out(hashed)
    except Exception:
        print(traceback.format_exc())

        return Response(opt_out_page("Něco se pokazilo / Something went wrong",
                                     "<p>Zkus to prosím znovu, nebo napiš na info@fablabbrno.cz. / "
                                     "Please try again, or write to info@fablabbrno.cz.</p>"),
                        500, mimetype="text/html")

    print("REMINDERS opt-out saved")

    return Response(opt_out_page("Hotovo / Done",
                                 "<p>Připomínky ti už posílat nebudeme. / We won’t send you reminders again.</p>"),
                    200, mimetype="text/html")
