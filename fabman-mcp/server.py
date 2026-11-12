import hmac
import logging
import os
import time
from functools import wraps
from typing import Dict, List, Optional

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken, TokenVerifier
from starlette.requests import Request
from starlette.responses import PlainTextResponse

import data
from gate import gate


logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("fabman-mcp")

MCP_TOKEN = os.getenv("MCP_TOKEN", "")
MIN_TOKEN_LENGTH = 32
NEWSLETTER_LIST_ID = int(os.getenv("ECOMAIL_NEWSLETTER_LIST_ID", "9"))


class SharedToken(TokenVerifier):
    """
    Phase 1: one long random token in the Authorization header. Read-only tools only - see SPEC.md.
    """
    async def verify_token(self, token: str) -> Optional[AccessToken]:
        if not hmac.compare_digest(token.encode(), MCP_TOKEN.encode()):
            return None

        return AccessToken(token=token, client_id="shared-token", scopes=[])


mcp = FastMCP(
    "FabLab Brno - Fabman",
    instructions=(
        "Read-only numbers about FabLab Brno members from Fabman and the Ecomail newsletter list. "
        "Every tool returns counts, never names, e-mails or phone numbers - do not ask for them here. "
        "Find ids with list_packages and list_resources first. Dates are YYYY-MM-DD."
    ),
    auth=SharedToken(),
)


def tool(fn):
    """
    The only way a tool is registered: its result goes through the privacy gate, and neither a Fabman error
    body nor a traceback can reach the model.
    """
    @wraps(fn)
    def wrapper(*args, **kwargs) -> Dict:
        started = time.time()

        try:
            payload = fn(*args, **kwargs)

        except data.DataError as e:
            log.warning("%s refused: %s", fn.__name__, e)
            raise ToolError(str(e))

        except Exception as e:
            log.error("%s failed: %s", fn.__name__, type(e).__name__)
            raise ToolError("The data could not be read. Nothing was returned.")

        try:
            safe = gate(payload)

        except Exception as e:
            log.error("%s: privacy gate failed (%s) - response withheld", fn.__name__, type(e).__name__)
            raise ToolError("The privacy gate failed, so nothing was returned.")

        log.info("%s ok in %.1fs, masked %s", fn.__name__, time.time() - started, safe.get("masked_values", 0))

        return safe

    return mcp.tool(wrapper)


@tool
def list_packages(refresh: bool = False) -> Dict:
    """Fabman packages (memberships) with their ids and how many active members hold each one today."""
    return data.list_packages(refresh)


@tool
def list_resources(refresh: bool = False) -> Dict:
    """Fabman resources (machines, doors) with their ids, for the resource_ids of activity."""
    return data.list_resources(refresh)


@tool
def members_with_package(package_ids: List[int], on_date: Optional[str] = None, refresh: bool = False) -> Dict:
    """
    How many active members hold any of the packages on a day (default today), per package,
    and how many of them have an e-mail address and a phone number on file.
    """
    return data.members_with_package(package_ids, on_date, refresh)


@tool
def activity(date_from: str, date_to: str, resource_ids: Optional[List[int]] = None) -> Dict:
    """
    Finished sessions between two days (at most 92 days apart): sessions, unique members and active hours,
    by resource and by ISO week. Without resource_ids it covers every resource, doors included.
    """
    return data.activity(date_from, date_to, resource_ids)


@tool
def package_cohort(package_id: int, exclude_started_since: Optional[str] = None,
                   exclude_member_ids: Optional[List[int]] = None, refresh: bool = False) -> Dict:
    """
    What people did after a package ended - for a course package such as the academy: how many came back at all,
    in the last year, in the last 3 months, and hold any package today. Split by the half-year the package started.
    exclude_started_since leaves out a run still in progress, exclude_member_ids leaves out staff.
    """
    return data.package_cohort(package_id, exclude_started_since, exclude_member_ids, refresh)


@tool
def newsletter_segments(refresh: bool = False) -> Dict:
    """
    The FabLab Brno newsletter list in Ecomail against Fabman: subscribers who are active members, inactive
    members or not in Fabman at all, and how many of the members came in the last year.
    """
    return data.newsletter_segments(NEWSLETTER_LIST_ID, refresh)


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


if __name__ == "__main__":
    if len(MCP_TOKEN) < MIN_TOKEN_LENGTH:
        raise SystemExit(f'MCP_TOKEN has to be set and at least {MIN_TOKEN_LENGTH} characters long')

    mcp.run(transport="http", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
