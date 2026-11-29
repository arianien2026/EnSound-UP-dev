"""Read-only startup gate for the independently provisioned Production database."""
from collections.abc import Iterator
import errno
import os
import ssl
from socket import gaierror

from psycopg import Error as PsycopgError, OperationalError
from psycopg.errors import ConnectionTimeout
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from sqlalchemy import inspect, text

from app.database import get_engine
from app.services.ecpay_stage import (
    PRODUCTION_ENVIRONMENT, checkout_enabled, get_payment_config, payment_environment,
)
from app.services.email_delivery import get_email_config
from scripts.check_neon_readonly import EXPECTED_REVISION, EXPECTED_TABLES, verify_driver_security


def _connection_errors(error: BaseException) -> Iterator[BaseException]:
    """Inspect driver wrappers and causal exceptions without rendering them."""
    pending = [error]
    seen = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        cause = current.__cause__
        if cause is None and not current.__suppress_context__:
            cause = current.__context__
        if cause is not None:
            pending.append(cause)
        if isinstance(current, DBAPIError) and isinstance(current.orig, BaseException):
            pending.append(current.orig)


def classify_connection_failure(error: Exception) -> str:
    codes = {_connection_code(item) for item in _connection_errors(error)} - {"UNKNOWN_CONNECTION_FAILURE"}
    return codes.pop() if len(codes) == 1 else "UNKNOWN_CONNECTION_FAILURE"


def _connection_code(driver_error: BaseException) -> str:
    """Return a fixed code. Driver details are used only for local matching."""
    if isinstance(driver_error, gaierror):
        return "DNS_FAILURE"
    if isinstance(driver_error, ssl.SSLError):
        return "TLS_FAILURE"
    if isinstance(driver_error, (TimeoutError, ConnectionTimeout)) or (
        isinstance(driver_error, OSError) and driver_error.errno == errno.ETIMEDOUT
    ):
        return "TIMEOUT"
    if isinstance(driver_error, (ConnectionRefusedError, ConnectionResetError)) or (
        isinstance(driver_error, OSError) and driver_error.errno in {
            errno.ECONNREFUSED, errno.ECONNRESET, errno.ENETUNREACH, errno.EHOSTUNREACH,
        }
    ):
        return "TCP_FAILURE"
    if isinstance(driver_error, PsycopgError) and (driver_error.sqlstate or "").startswith("28"):
        return "AUTH_FAILURE"
    if isinstance(driver_error, OperationalError):
        detail = str(driver_error).lower()
        matches = [
            code for code, phrases in (
                ("DNS_FAILURE", ("could not translate host name", "could not resolve hostname")),
                ("TCP_FAILURE", ("connection refused", "network is unreachable", "no route to host")),
                ("TLS_FAILURE", ("certificate verify failed", "does not match host name",
                                 "root certificate file", "ssl error:", "server does not support ssl")),
                ("AUTH_FAILURE", ("password authentication failed", "no password supplied",
                                  "no pg_hba.conf entry")),
                ("TIMEOUT", ("timeout expired", "connection timed out", "connection timeout expired")),
            )
            if any(phrase in detail for phrase in phrases)
        ]
        if len(matches) == 1:
            return matches[0]
    return "UNKNOWN_CONNECTION_FAILURE"


def connection_failure_family(error: Exception) -> str:
    """Report a fixed family label for an otherwise unclassified error."""
    for item in _connection_errors(error):
        if isinstance(item, PsycopgError):
            if item.sqlstate == "3D000":
                return "POSTGRES_INVALID_CATALOG"
            if item.sqlstate == "53300":
                return "POSTGRES_TOO_MANY_CONNECTIONS"
            if item.sqlstate == "57P03":
                return "POSTGRES_CANNOT_CONNECT_NOW"
            if item.sqlstate:
                return "POSTGRES_SQLSTATE_PRESENT"
            if isinstance(item, OperationalError):
                detail = str(item).lower()
                if "server closed the connection unexpectedly" in detail:
                    return "LIBPQ_PEER_CLOSED"
                if "invalid connection option" in detail:
                    return "LIBPQ_INVALID_OPTION"
                return "LIBPQ_OPERATIONAL"
            return "PSYCOPG_ERROR"
        if isinstance(item, OSError):
            return "OS_ERROR"
    return "SQLALCHEMY_ERROR" if isinstance(error, SQLAlchemyError) else "OTHER_ERROR"


def verify(report_stage=lambda _stage: None) -> None:
    report_stage("PAYMENT_ENVIRONMENT")
    environment = payment_environment()
    if environment != PRODUCTION_ENVIRONMENT:
        raise ValueError("Production configuration required")
    if checkout_enabled(environment) or os.environ.get("EMAIL_TRANSPORT") != "disabled":
        report_stage("INTEGRATION_CONFIG")
        get_payment_config()
        if get_email_config().transport != "gmail_api":
            raise ValueError("Production Gmail configuration required")
    report_stage("DATABASE_CONFIG")
    engine = get_engine()
    report_stage("DATABASE_CONNECT")
    with engine.connect() as connection:
        report_stage("READ_ONLY_TRANSACTION")
        connection.execute(text("SET TRANSACTION READ ONLY"))
        report_stage("DATABASE_IDENTITY_TLS")
        verify_driver_security(connection.connection.driver_connection, engine.url.host, engine.url.database)
        report_stage("SCHEMA")
        version = int(connection.scalar(text("SHOW server_version_num")))
        revisions = connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars().all()
        tables = set(inspect(connection).get_table_names(schema="public"))
        if not 180000 <= version < 190000 or revisions != [EXPECTED_REVISION] or not EXPECTED_TABLES <= tables:
            raise RuntimeError("Production schema mismatch")


def main() -> None:
    stage = "PAYMENT_ENVIRONMENT"

    def report_stage(value: str) -> None:
        nonlocal stage
        stage = value

    try:
        verify(report_stage)
    except Exception as error:
        if stage == "DATABASE_CONNECT":
            code = classify_connection_failure(error)
            stage = f"{stage}/{code}"
            if code == "UNKNOWN_CONNECTION_FAILURE":
                stage = f"{stage}/{connection_failure_family(error)}"
        raise SystemExit(f"Production startup check failed [{stage}]") from None
    print("Production startup check passed")


if __name__ == "__main__":
    main()
