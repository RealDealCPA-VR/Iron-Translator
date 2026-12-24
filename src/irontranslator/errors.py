"""Structured errors. A tool never returns a bare message: every failure has a code and a remedy."""

from __future__ import annotations

from typing import Any

CODES = {
    "INVALID_ARGUMENTS": (1001, "Fix the arguments and call again."),
    "UNKNOWN_CAPABILITY": (1002, "List the tools to see what this adapter offers."),
    "BAD_FILE": (1003, "Correct the file, restore it from the workspace's history folder, or run `iron build` again."),
    "READ_ONLY": (
        2001,
        "Only a person can allow writes, with `iron policy <workspace> --mode read_write`. A file edit does not.",
    ),
    "NOT_APPROVED": (
        2002,
        "Only a person can approve this tool, with `iron policy <workspace> --approve <tool>`. A file edit does not.",
    ),
    "BLOCKED": (2003, "The operator has blocked this tool in policy.json."),
    "VERSION_CHANGED": (2004, "Run `iron drift` and accept the result before writing to the updated application."),
    "APP_NOT_RUNNING": (3001, "Start the application, sign in if needed, then call again."),
    "SIGN_IN_REQUIRED": (3002, "A person must sign in to the application. Iron Translator never handles credentials."),
    "BLOCKED_BY_WINDOW": (3003, "Close the open window in the application, then call again."),
    "NOT_RESPONDING": (3004, "Wait for the application to finish or answer again, then call again."),
    "SEVERAL_COPIES": (3005, "Close the extra copies of the application, so that it is clear which one to use."),
    "ELEMENT_NOT_FOUND": (4001, "The application may have changed. Run `iron drift`."),
    "ELEMENT_AMBIGUOUS": (4002, "More than one control matches. Run `iron drift`; the runtime never guesses."),
    "ELEMENT_NOT_READY": (4003, "The control is disabled or read-only in the application's current state."),
    "ACTION_FAILED": (4004, "The application did not accept the action."),
    "READBACK_MISMATCH": (
        4005,
        "The application changed the value, and nothing was submitted. If `now` means the same, send it in that form.",
    ),
    "WINDOW_NOT_CONFIRMED": (
        4007,
        "If `window` is the right client or file, call again with expected_window set to it. If not, ask a person to "
        "open the right one.",
    ),
    "OUTCOME_UNKNOWN": (4006, "Do not repeat the call. Read the screen first, to see whether it took effect."),
    "BACKEND_ERROR": (5001, "See the message from the application or SDK."),
    "UNSUPPORTED": (5002, "This route is not supported on this machine."),
}


class IronError(Exception):
    def __init__(self, name: str, message: str, **context: Any):
        super().__init__(message)
        self.name = name
        self.code, self.remediation = CODES[name]
        self.message = message
        self.context = context

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": False,
            "code": self.code,
            "error": self.name,
            "message": self.message,
            "remediation": self.remediation,
            "context": self.context,
        }
