"""Redfish error responses, built from the DMTF Base message registry."""

from __future__ import annotations

REGISTRY = "Base.1.16.0"

# MessageId -> (message template, severity, resolution)
_BASE = {
    "Success": ("The request completed successfully.", "OK", "None."),
    "GeneralError": (
        "A general error has occurred. See Resolution for information on how to resolve "
        "the error, or @Message.ExtendedInfo if Resolution is not provided.",
        "Critical",
        "None.",
    ),
    "ResourceNotFound": (
        "The requested resource of type {0} named '{1}' was not found.",
        "Critical",
        "Provide a valid resource identifier and resubmit the request.",
    ),
    "NoValidSession": (
        "There is no valid session established with the implementation.",
        "Critical",
        "Establish a session before attempting any operations.",
    ),
    "InsufficientPrivilege": (
        "There are insufficient privileges for the account or credentials associated with "
        "the current session to perform the requested operation.",
        "Critical",
        "Either abandon the operation or change the associated access rights and resubmit "
        "the request if the operation failed.",
    ),
    "ActionParameterMissing": (
        "The action {0} requires the parameter {1} to be present in the request body.",
        "Critical",
        "Supply the action with the required parameter in the request body when the request "
        "is resubmitted.",
    ),
    "ActionParameterValueNotInList": (
        "The value '{0}' for the parameter {1} in the action {2} is not in the list of "
        "acceptable values.",
        "Warning",
        "Choose a value from the enumeration list that the implementation can support and "
        "resubmit the request if the operation failed.",
    ),
    "PropertyValueNotInList": (
        "The value '{0}' for the property {1} is not in the list of acceptable values.",
        "Warning",
        "Choose a value from the enumeration list that the implementation can support and "
        "resubmit the request if the operation failed.",
    ),
    "PropertyValueTypeError": (
        "The value '{0}' for the property {1} is not a type that the property can accept.",
        "Warning",
        "Correct the value for the property in the request body and resubmit the request if "
        "the operation failed.",
    ),
    "PropertyUnknown": (
        "The property {0} is not in the list of valid properties for the resource.",
        "Warning",
        "Remove the unknown property from the request body and resubmit the request if the "
        "operation failed.",
    ),
    "PropertyNotWritable": (
        "The property {0} is a read-only property and cannot be assigned a value.",
        "Warning",
        "Remove the property from the request body and resubmit the request if the operation "
        "failed.",
    ),
    "MalformedJSON": (
        "The request body submitted was malformed JSON and could not be parsed by the "
        "receiving service.",
        "Critical",
        "Ensure that the request body is valid JSON and resubmit the request.",
    ),
    "OperationNotAllowed": (
        "The HTTP method is not allowed in the current service state.",
        "Critical",
        "Do not attempt this operation again until the service state allows it.",
    ),
    "ActionNotSupported": (
        "The action {0} is not supported by the resource.",
        "Critical",
        "The action supplied cannot be resubmitted to the implementation.  Perhaps the action "
        "was invalid, the wrong resource was the target or the implementation documentation "
        "may be of assistance.",
    ),
    "ServiceTemporarilyUnavailable": (
        "The service is temporarily unavailable.  Retry in {0} seconds.",
        "Critical",
        "Wait for the indicated retry duration and retry the operation.",
    ),
    "ResourceAtUriUnauthorized": (
        "While accessing the resource at '{0}', the service received an authorization error '{1}'.",
        "Critical",
        "Ensure that the appropriate access is provided for the service in order for it to "
        "access the URI.",
    ),
}


def message(msg_id: str, *args: object) -> dict:
    text, sev, res = _BASE[msg_id]
    return {
        "@odata.type": "#Message.v1_1_1.Message",
        "MessageId": f"{REGISTRY}.{msg_id}",
        "Message": text.format(*args),
        "MessageArgs": [str(a) for a in args],
        "MessageSeverity": sev,
        "Resolution": res,
    }


class RedfishError(Exception):
    def __init__(self, http_status: int, msg_id: str, *args: object, detail: str = "") -> None:
        super().__init__(msg_id)
        self.http_status = http_status
        self.msg_id = msg_id
        self.args_ = args
        self.detail = detail  # why, in plain words, when the Base message is too generic

    def body(self) -> dict:
        info = [message(self.msg_id, *self.args_)]
        if self.detail:
            info[0]["Message"] += f" {self.detail}"
        return {
            "error": {
                "code": f"{REGISTRY}.{self.msg_id}",
                "message": info[0]["Message"],
                "@Message.ExtendedInfo": info,
            }
        }


def not_found(kind: str, name: str) -> RedfishError:
    return RedfishError(404, "ResourceNotFound", kind, name)


def success() -> dict:
    return {"@Message.ExtendedInfo": [message("Success")]}
