import os
import subprocess
import sys
from pathlib import Path

import pytest
from psycopg import errors
from sqlalchemy.exc import OperationalError as WrappedOperationalError

from scripts.check_production_startup import classify_connection_failure, connection_failure_family

BACKEND = Path(__file__).resolve().parents[1]

HARNESS = """
import sys
from unittest.mock import MagicMock, patch

from scripts import check_production_startup as startup

stage = sys.argv[1]
engine = MagicMock()
connection = engine.connect.return_value.__enter__.return_value
connection.scalar.return_value = "180007"
revision_query = connection.execute.return_value.scalars.return_value
revision_query.all.return_value = [startup.EXPECTED_REVISION]
inspection = MagicMock()
inspection.get_table_names.return_value = startup.EXPECTED_TABLES

with (
    patch.object(startup, "get_engine", return_value=engine) as get_engine,
    patch.object(startup, "payment_environment",
                 return_value=startup.PRODUCTION_ENVIRONMENT) as payment_env,
    patch.object(startup, "get_payment_config") as payment_config,
    patch.object(startup, "verify_driver_security") as tls_check,
    patch.object(startup, "inspect", return_value=inspection),
):
    failures = {
        "PAYMENT_ENVIRONMENT": payment_env,
        "INTEGRATION_CONFIG": payment_config,
        "DATABASE_CONFIG": get_engine,
        "DATABASE_CONNECT": engine.connect,
        "READ_ONLY_TRANSACTION": connection.execute,
        "DATABASE_IDENTITY_TLS": tls_check,
        "SCHEMA": connection.scalar,
    }
    if stage != "SUCCESS":
        failures[stage].side_effect = RuntimeError("SYNTHETIC_SECRET_MUST_NOT_APPEAR")

    startup.main()
    assert str(connection.execute.call_args_list[0].args[0]) == "SET TRANSACTION READ ONLY"
    tls_check.assert_called_once_with(
        connection.connection.driver_connection, engine.url.host, engine.url.database
    )
    revision_query.all.assert_called_once()
    inspection.get_table_names.assert_called_once_with(schema="public")
    payment_config.assert_not_called()
"""


def run_startup(stage):
    return subprocess.run(
        [sys.executable, "-c", HARNESS, stage],
        cwd=BACKEND,
        env={
            "PATH": os.defpath,
            "EMAIL_TRANSPORT": "gmail_api" if stage == "INTEGRATION_CONFIG" else "disabled",
            "ECPAY_PAYMENT_ENV": "production",
            "ECPAY_PRODUCTION_CHECKOUT_ENABLED": "0",
        },
        capture_output=True,
        text=True,
        timeout=15,
    )


@pytest.mark.parametrize(
    "stage",
    [
        "PAYMENT_ENVIRONMENT",
        "INTEGRATION_CONFIG",
        "DATABASE_CONFIG",
        "DATABASE_CONNECT",
        "READ_ONLY_TRANSACTION",
        "DATABASE_IDENTITY_TLS",
        "SCHEMA",
    ],
)
def test_startup_failure_emits_only_fixed_code_and_exits_nonzero(stage):
    result = run_startup(stage)
    assert result.returncode == 1
    assert result.stdout == ""
    code = "DATABASE_CONNECT/UNKNOWN_CONNECTION_FAILURE/OTHER_ERROR" if stage == "DATABASE_CONNECT" else stage
    assert result.stderr == f"Production startup check failed [{code}]\n"


def test_success_preserves_existing_startup_output():
    result = run_startup("SUCCESS")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Production startup check passed\n"
    assert result.stderr == ""


@pytest.mark.parametrize(
    ("detail", "code"),
    [
        ("could not translate host name", "DNS_FAILURE"),
        ("connection refused", "TCP_FAILURE"),
        ("SSL error: certificate verify failed", "TLS_FAILURE"),
        ("password authentication failed", "AUTH_FAILURE"),
        ("connection timeout expired", "TIMEOUT"),
        ("unspecified driver error", "UNKNOWN_CONNECTION_FAILURE"),
        ("connection refused followed by timeout expired", "UNKNOWN_CONNECTION_FAILURE"),
    ],
)
def test_connection_diagnostic_emits_only_fixed_code(detail, code):
    harness = HARNESS.replace(
        'RuntimeError("SYNTHETIC_SECRET_MUST_NOT_APPEAR")',
        'WrappedOperationalError(None, None, OperationalError(sys.argv[2]))',
    )
    harness = """from psycopg import OperationalError
from sqlalchemy.exc import OperationalError as WrappedOperationalError
""" + harness
    result = subprocess.run(
        [sys.executable, "-c", harness, "DATABASE_CONNECT", detail + " SYNTHETIC_SECRET"],
        cwd=BACKEND,
        env={"PATH": os.defpath, "EMAIL_TRANSPORT": "disabled"},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    suffix = "/LIBPQ_OPERATIONAL" if code == "UNKNOWN_CONNECTION_FAILURE" else ""
    assert result.stderr == f"Production startup check failed [DATABASE_CONNECT/{code}{suffix}]\n"


def test_authentication_sqlstate_classifies_without_message():
    wrapped = WrappedOperationalError(None, None, errors.InvalidPassword("synthetic"))
    assert classify_connection_failure(wrapped) == "AUTH_FAILURE"


def test_actual_local_driver_connection_refused():
    from socket import AF_INET, SOCK_STREAM, socket

    from sqlalchemy import create_engine

    # Reserve a localhost port without listening. No external connection is made.
    with socket(AF_INET, SOCK_STREAM) as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
        engine = create_engine(
            f"postgresql+psycopg://synthetic@127.0.0.1:{port}/synthetic",
            connect_args={"connect_timeout": 2, "sslmode": "verify-full"},
        )
        try:
            with pytest.raises(WrappedOperationalError) as failure:
                engine.connect()
            assert classify_connection_failure(failure.value) == "TCP_FAILURE"
        finally:
            engine.dispose()


def test_wrapped_driver_error_with_chained_os_errno():
    import errno

    from psycopg import OperationalError

    driver = OperationalError("private synthetic information")
    driver.__cause__ = OSError(errno.ENETUNREACH, "private synthetic address")
    wrapped = WrappedOperationalError(None, None, driver)
    assert classify_connection_failure(wrapped) == "TCP_FAILURE"


def test_cyclic_chain_terminates_with_unknown():
    error = RuntimeError("private synthetic information")
    error.__cause__ = error
    assert classify_connection_failure(error) == "UNKNOWN_CONNECTION_FAILURE"
    assert connection_failure_family(error) == "OTHER_ERROR"


def test_sqlstate_family_for_invalid_catalog():
    error = errors.InvalidCatalogName("private synthetic database")
    assert classify_connection_failure(error) == "UNKNOWN_CONNECTION_FAILURE"
    assert connection_failure_family(error) == "POSTGRES_INVALID_CATALOG"


def test_driver_timeout_type_does_not_require_message_matching():
    error = WrappedOperationalError(None, None, errors.ConnectionTimeout("private synthetic value"))
    assert classify_connection_failure(error) == "TIMEOUT"


@pytest.mark.parametrize(("detail", "family"), [
    ("server closed the connection unexpectedly", "LIBPQ_PEER_CLOSED"),
    ("invalid connection option", "LIBPQ_INVALID_OPTION"),
])
def test_libpq_family_uses_fixed_labels(detail, family):
    from psycopg import OperationalError

    error = WrappedOperationalError(None, None, OperationalError(detail + " SYNTHETIC_SECRET"))
    assert classify_connection_failure(error) == "UNKNOWN_CONNECTION_FAILURE"
    assert connection_failure_family(error) == family
