"""The SOAP contract in ONE place.

My sandbox could not reach the real core system, so these names are the
best-guess contract. Run `python -m scripts.probe_core` against the sandbox,
read the WSDL it prints, and edit only this file to match. The client, the
mock and the tests all read from here.
"""
NAMESPACE = "http://starrhealth.example/core/v1"
SOAP_ACTION = "http://starrhealth.example/core/v1/{op}"

OPERATIONS = {
    "login": {"name": "Login", "fields": {"username": "Username", "password": "Password"}},
    "member": {"name": "GetPolicy", "fields": {"token": "SessionToken", "policy_number": "PolicyNumber"}},
    "submit": {"name": "SubmitClaimDecision", "fields": {
        "token": "SessionToken", "claim_id": "ClaimId", "decision": "Decision",
        "payable_amount": "PayableAmount", "reason": "Remarks", "idempotency_key": "RequestId"}},
    "status": {"name": "GetClaimStatus", "fields": {"token": "SessionToken", "claim_id": "ClaimId"}},
}

# Response elements are matched by local name, case-insensitive, first alias found wins.
RESPONSE_ALIASES = {
    "token": ["SessionToken", "Token", "SessionId", "AuthToken"],
    "name": ["MemberName", "Name", "InsuredName"],
    "plan": ["Plan", "PlanName", "Product", "ProductName"],
    "dob": ["DateOfBirth", "DOB", "BirthDate"],
    "age": ["Age"],
    "sum_insured": ["SumInsured", "SI", "SumAssured"],
    "first_policy_start": ["FirstPolicyStartDate", "FirstPolicyStart", "InceptionDate", "PolicyStartDate"],
    "policy_status": ["PolicyStatus", "Status"],
    "reference": ["ReferenceNumber", "Reference", "ClaimReference", "TransactionId", "Ref"],
    "claim_status": ["ClaimStatus", "Status"],
}

SESSION_FAULT_WORDS = ("session", "expired", "token", "unauthor", "login", "auth")
RETRY_FAULT_WORDS = ("system_busy", "busy", "try again")