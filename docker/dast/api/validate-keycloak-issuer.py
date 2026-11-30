#!/usr/bin/env python3
"""Prove that local Keycloak discovery and JWTs use the canonical issuer."""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


CONSENT_VALUE = "I_HAVE_FRESH_KEYCLOAK_ISSUER_VALIDATION_AUTHORIZATION"
CANONICAL_BASE_URL = "http://keycloak:8181"
REQUIRED_AUDIENCE = "clients-service"
# The dedicated News direct-grant client emits only its configured service audience.
# Accept exactly that audience; any additional service audience blocks the phase.
NEWS_REQUIRED_AUDIENCES = frozenset({"news-service"})
# The dedicated Payments direct-grant client emits only its configured service audience.
PAYMENTS_REQUIRED_AUDIENCES = frozenset({"payments-service"})
CLOCK_SKEW_SECONDS = 60
# Keycloak's local realm signs access tokens with RSA. Restricting this proof to RS256
# prevents algorithm confusion and makes the accepted cryptographic policy explicit.
ALLOWED_ALGORITHMS = {"RS256": "sha256"}


class IssuerValidationError(RuntimeError):
    pass


def require_environment(name: str) -> str:
    value = os.environ.get(name, "")
    if not value or value.startswith("CHANGE_ME"):
        raise IssuerValidationError(f"Missing completed local value: {name}")
    return value


def expected_issuer(realm: str) -> str:
    return f"{CANONICAL_BASE_URL}/realms/{realm}"


def request_json(url: str, *, data: bytes | None = None, basic_auth: tuple[str, str] | None = None) -> dict:
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if basic_auth is not None:
        client_id, client_secret = basic_auth
        credentials = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {credentials}"
    request = Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        raise IssuerValidationError(f"Keycloak issuer validation failed: HTTP {error.code}.") from error
    except (URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise IssuerValidationError("Keycloak issuer validation failed: unavailable or invalid JSON.") from error
    if not isinstance(payload, dict):
        raise IssuerValidationError("Keycloak issuer validation failed: malformed JSON object.")
    return payload


def decode_json_segment(segment: str, description: str) -> dict:
    padded = segment + "=" * (-len(segment) % 4)
    try:
        value = json.loads(
            base64.urlsafe_b64decode(padded).decode("utf-8"),
            parse_float=Decimal,
            parse_int=Decimal,
            parse_constant=lambda constant: (_ for _ in ()).throw(ValueError(f"invalid JSON constant: {constant}")),
        )
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise IssuerValidationError(f"Keycloak issuer validation failed: unreadable {description}.") from error
    if not isinstance(value, dict):
        raise IssuerValidationError(f"Keycloak issuer validation failed: malformed {description}.")
    return value


def split_jwt(token: str) -> tuple[str, str, str]:
    parts = token.split(".")
    if len(parts) != 3:
        raise IssuerValidationError("Keycloak issuer validation failed: malformed access token.")
    if not all(parts):
        raise IssuerValidationError("Keycloak issuer validation failed: malformed access token.")
    return parts[0], parts[1], parts[2]


def base64url_bytes(value: str, description: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except ValueError as error:
        raise IssuerValidationError(f"Keycloak issuer validation failed: invalid {description}.") from error


def der_length(length: int) -> bytes:
    if length < 128:
        return bytes([length])
    encoded = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(encoded)]) + encoded


def der_integer(value: bytes) -> bytes:
    value = value.lstrip(b"\x00") or b"\x00"
    if value[0] & 0x80:
        value = b"\x00" + value
    return b"\x02" + der_length(len(value)) + value


def rsa_public_key_pem(jwk: dict) -> bytes:
    if jwk.get("kty") != "RSA" or not isinstance(jwk.get("n"), str) or not isinstance(jwk.get("e"), str):
        raise IssuerValidationError("Keycloak issuer validation failed: selected JWK is not a usable RSA public key.")
    rsa_key = der_integer(base64url_bytes(jwk["n"], "JWK modulus")) + der_integer(base64url_bytes(jwk["e"], "JWK exponent"))
    rsa_key = b"\x30" + der_length(len(rsa_key)) + rsa_key
    algorithm = bytes.fromhex("300d06092a864886f70d0101010500")
    bit_string = b"\x03" + der_length(len(rsa_key) + 1) + b"\x00" + rsa_key
    public_key = algorithm + bit_string
    der = b"\x30" + der_length(len(public_key)) + public_key
    return b"-----BEGIN PUBLIC KEY-----\n" + base64.encodebytes(der) + b"-----END PUBLIC KEY-----\n"


def selected_jwk(jwks: dict, key_id: str) -> dict:
    keys = jwks.get("keys")
    if not isinstance(keys, list):
        raise IssuerValidationError("Keycloak issuer validation failed: malformed JWKS.")
    matches = [key for key in keys if isinstance(key, dict) and key.get("kid") == key_id]
    if len(matches) != 1:
        raise IssuerValidationError("Keycloak issuer validation failed: signing key id was not uniquely found in JWKS.")
    return matches[0]


def verify_signature(signing_input: str, signature: str, jwk: dict, digest: str) -> None:
    openssl = shutil.which("openssl")
    if openssl is None:
        raise IssuerValidationError("Keycloak issuer validation failed: required OpenSSL runtime is unavailable.")
    # Keep signing input, signature, and generated public key in a private temporary directory;
    # none of the JWT material appears in process arguments, stdout, or persisted evidence.
    with tempfile.TemporaryDirectory() as directory:
        key_path = os.path.join(directory, "jwks-public-key.pem")
        message_path = os.path.join(directory, "jwt-signing-input")
        signature_path = os.path.join(directory, "jwt-signature")
        with open(key_path, "wb") as key_file, open(message_path, "wb") as message_file, open(signature_path, "wb") as signature_file:
            key_file.write(rsa_public_key_pem(jwk))
            message_file.write(signing_input.encode("ascii"))
            signature_file.write(base64url_bytes(signature, "JWT signature"))
        for path in (key_path, message_path, signature_path):
            os.chmod(path, 0o600)
        try:
            result = subprocess.run([openssl, "dgst", f"-{digest}", "-verify", key_path, "-signature", signature_path, message_path], capture_output=True, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise IssuerValidationError("Keycloak issuer validation failed: OpenSSL signature verification was unavailable.") from error
    if result.returncode != 0:
        raise IssuerValidationError("Keycloak issuer validation failed: access-token signature is invalid.")


def numeric_claim(claims: dict, name: str) -> Decimal:
    value = claims.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise IssuerValidationError(f"Keycloak issuer validation failed: {name} claim is missing or invalid.")
    numeric_value = Decimal(value)
    if not numeric_value.is_finite():
        raise IssuerValidationError(f"Keycloak issuer validation failed: {name} claim is missing or invalid.")
    return numeric_value


def validate_audiences(claims: dict, expected_audiences: frozenset[str]) -> None:
    """Require an exact immutable audience set, not merely audience inclusion."""
    audience = claims.get("aud")
    audiences = [audience] if isinstance(audience, str) else audience
    if not isinstance(audiences, list) or not audiences or not all(isinstance(item, str) for item in audiences):
        raise IssuerValidationError("Keycloak issuer validation failed: access-token audience is missing or malformed.")
    if len(audiences) != len(set(audiences)) or frozenset(audiences) != expected_audiences:
        raise IssuerValidationError("Keycloak issuer validation failed: access-token audiences differ from the immutable required audience set.")


def validate_claims(claims: dict, issuer: str, now: int | Decimal, expected_audience: str = REQUIRED_AUDIENCE, expected_audiences: frozenset[str] | None = None) -> None:
    if claims.get("iss") != issuer:
        raise IssuerValidationError("Keycloak issuer validation failed: access-token issuer does not match canonical discovery issuer.")
    if expected_audiences is not None:
        validate_audiences(claims, expected_audiences)
    else:
        audience = claims.get("aud")
        audiences = [audience] if isinstance(audience, str) else audience
        if not isinstance(audiences, list) or expected_audience not in audiences or not all(isinstance(item, str) for item in audiences):
            raise IssuerValidationError(f"Keycloak issuer validation failed: access-token audience does not include {expected_audience}.")
    expiration = numeric_claim(claims, "exp")
    issued_at = numeric_claim(claims, "iat")
    not_before = numeric_claim(claims, "nbf") if "nbf" in claims else None
    current_time = Decimal(now)
    if expiration <= current_time - CLOCK_SKEW_SECONDS:
        raise IssuerValidationError("Keycloak issuer validation failed: access token is expired.")
    if not_before is not None and not_before > current_time + CLOCK_SKEW_SECONDS:
        raise IssuerValidationError("Keycloak issuer validation failed: access token is not yet valid.")
    if issued_at > current_time + CLOCK_SKEW_SECONDS:
        raise IssuerValidationError("Keycloak issuer validation failed: access token was issued in the future.")


def validate_access_token(token: str, jwks: dict, issuer: str, *, now: int | Decimal | None = None, expected_audience: str = REQUIRED_AUDIENCE, expected_audiences: frozenset[str] | None = None) -> None:
    header_segment, payload_segment, signature_segment = split_jwt(token)
    header = decode_json_segment(header_segment, "access-token header")
    claims = decode_json_segment(payload_segment, "access-token claims")
    algorithm = header.get("alg")
    key_id = header.get("kid")
    if not isinstance(algorithm, str) or algorithm not in ALLOWED_ALGORITHMS:
        raise IssuerValidationError("Keycloak issuer validation failed: access-token algorithm is not allowed.")
    if not isinstance(key_id, str) or not key_id:
        raise IssuerValidationError("Keycloak issuer validation failed: access-token key id is missing.")
    jwk = selected_jwk(jwks, key_id)
    if jwk.get("alg") not in (None, algorithm) or jwk.get("use") not in (None, "sig"):
        raise IssuerValidationError("Keycloak issuer validation failed: JWKS key is not allowed for this token algorithm.")
    verify_signature(f"{header_segment}.{payload_segment}", signature_segment, jwk, ALLOWED_ALGORITHMS[algorithm])
    validate_claims(claims, issuer, Decimal(str(time.time())) if now is None else now, expected_audience, expected_audiences)


def validate_discovery(discovery: dict, issuer: str) -> None:
    required_endpoints = {
        "issuer": issuer,
        "authorization_endpoint": f"{issuer}/protocol/openid-connect/auth",
        "token_endpoint": f"{issuer}/protocol/openid-connect/token",
        "jwks_uri": f"{issuer}/protocol/openid-connect/certs",
    }
    if any(discovery.get(name) != value for name, value in required_endpoints.items()):
        raise IssuerValidationError("Keycloak discovery does not use the canonical issuer and OIDC endpoints.")


def main() -> int:
    if os.environ.get("DAST_ISSUER_VALIDATION_CONSENT") != CONSENT_VALUE:
        raise IssuerValidationError("Keycloak issuer validation requires fresh, specific consent; no request was sent.")
    realm = require_environment("KEYCLOAK_REALM")
    issuer = expected_issuer(realm)
    discovery = request_json(f"{issuer}/.well-known/openid-configuration")
    validate_discovery(discovery, issuer)
    jwks = request_json(discovery["jwks_uri"])
    token_response = request_json(
        discovery["token_endpoint"],
        data=urlencode({
            "grant_type": "password",
            "username": require_environment("DAST_API_USERNAME"),
            "password": require_environment("DAST_API_PASSWORD"),
        }).encode("utf-8"),
        basic_auth=(
            require_environment("DAST_API_CLIENT_ID"),
            require_environment("DAST_API_CLIENT_SECRET"),
        ),
    )
    token = token_response.get("access_token")
    if not isinstance(token, str):
        raise IssuerValidationError("Keycloak issuer validation failed: token endpoint returned no access token.")
    validate_access_token(token, jwks, issuer)
    print(json.dumps({"canonical_issuer": issuer, "discovery_issuer_verified": True, "jwt_audience_verified": REQUIRED_AUDIENCE, "jwt_issuer_verified": True, "jwt_signature_verified": True, "jwt_time_claims_verified": True}, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except IssuerValidationError as error:
        print(json.dumps({"issuer_validation": "blocked", "reason": str(error)}, sort_keys=True), file=sys.stderr)
        raise SystemExit(1)
