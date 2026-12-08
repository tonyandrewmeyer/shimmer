#! /usr/bin/env python

"""Unit tests for Shimmer - Pebble CLI Client."""

import datetime
import inspect
import io
import json
import os
import subprocess
from unittest.mock import Mock, patch

import ops
import pytest
import yaml
from pytest_mock import MockerFixture

from shimmer import ExecProcess, PebbleCliClient


class TestPebbleCliClient:
    """Test cases for PebbleCliClient class."""

    @pytest.fixture
    def mock_subprocess(self):
        """Mock subprocess for testing."""
        with patch("shimmer._runner.subprocess") as mock_sub:
            mock_result = Mock()
            mock_result.returncode = 0
            mock_result.stdout = ""
            mock_result.stderr = ""
            mock_sub.run.return_value = mock_result
            mock_sub.TimeoutExpired = subprocess.TimeoutExpired
            mock_sub.CalledProcessError = subprocess.CalledProcessError
            yield mock_sub

    @pytest.fixture
    def client(self):
        """Create a test client instance."""
        return PebbleCliClient(pebble_binary="mock-pebble")

    def test_init_default_params(self):
        """Test client initialization with default parameters."""
        client = PebbleCliClient()
        assert client.timeout == 5.0
        assert client.pebble_binary == "pebble"

    def test_init_with_socket_path(self):
        """Test client initialization with socket path."""
        socket_path = "/tmp/test/.pebble.socket"
        client = PebbleCliClient(socket_path=socket_path)

        expected_pebble_dir = "/tmp/test"
        assert client._env["PEBBLE"] == expected_pebble_dir
        assert client._env["PEBBLE_SOCKET"] == socket_path

    def test_run_command_success(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test successful command execution."""
        mock_subprocess.run.return_value.stdout = "success"

        result = client._run_command(["test", "command"])

        mock_subprocess.run.assert_called_once()
        assert result.stdout == "success"

    def test_run_command_with_input(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test command execution with input data."""
        mock_subprocess.run.return_value.stdout = "success"

        client._run_command(["test"], input_data="test input")

        call_args = mock_subprocess.run.call_args
        assert call_args[1]["input"] == "test input"

    def test_run_command_timeout(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test command timeout handling."""
        mock_subprocess.run.side_effect = subprocess.TimeoutExpired("cmd", 5.0)

        with pytest.raises(ops.pebble.TimeoutError) as exc_info:
            client._run_command(["test"])

        # As in ops.pebble.Client, a timeout is also a ConnectionError.
        assert isinstance(exc_info.value, ops.pebble.ConnectionError)

    # Captured from the Pebble v1.33.3 CLI with no daemon listening.
    @pytest.mark.parametrize(
        "message",
        [
            'cannot communicate with server: Post "http://localhost/v1/layers": '
            'socket "/pebble/.pebble.socket" not found',
            "cannot obtain system details: cannot communicate with server: "
            'Get "http://localhost/v1/system-info": socket "/pebble/.pebble.socket" not found',
            'cannot communicate with server: Get "http://localhost/v1/services?names=": '
            "dial unix /pebble/.pebble.socket: connect: connection refused",
            'cannot communicate with server: Post "http://localhost/v1/files": '
            'cannot stat "/pebble/.pebble.socket": stat /pebble/.pebble.socket: '
            "permission denied",
        ],
    )
    def test_run_command_connection_error(
        self, mock_subprocess: Mock, client: PebbleCliClient, message: str
    ):
        """Failing to reach the daemon is a ConnectionError, not an APIError."""
        mock_subprocess.run.side_effect = subprocess.CalledProcessError(
            1, "cmd", stderr=f"error: {message}"
        )

        with pytest.raises(ops.pebble.ConnectionError) as exc_info:
            client._run_command(["test"])

        assert str(exc_info.value) == message

    def test_file_operation_connection_error(self, mock_subprocess: Mock, client: PebbleCliClient):
        """An unreadable socket is not reported as a permission problem with the path."""
        mock_subprocess.run.side_effect = subprocess.CalledProcessError(
            1,
            "cmd",
            stderr='error: cannot communicate with server: Post "http://localhost/v1/files": '
            'cannot stat "/pebble/.pebble.socket": stat /pebble/.pebble.socket: '
            "permission denied",
        )

        with pytest.raises(ops.pebble.ConnectionError):
            client.make_dir("/x")

    def test_connection_error_phrase_in_daemon_message(
        self, mock_subprocess: Mock, client: PebbleCliClient
    ):
        """A path that contains the phrase is still an error from the daemon."""
        mock_subprocess.run.side_effect = subprocess.CalledProcessError(
            1,
            "cmd",
            stderr="error: stat /cannot communicate with server: no such file or directory",
        )

        with pytest.raises(ops.pebble.APIError) as exc_info:
            client._run_command(["test"])

        assert exc_info.value.code == 404

    def test_run_command_api_error(self, mock_subprocess: Mock, client: PebbleCliClient):
        """An unclassifiable CLI error maps to a 500 with the stripped message."""
        mock_subprocess.run.side_effect = subprocess.CalledProcessError(
            1, "cmd", stderr="error: something went wrong"
        )

        with pytest.raises(ops.pebble.APIError) as exc_info:
            client._run_command(["test"])

        err = exc_info.value
        # The "error:" prefix is stripped so the message matches the socket
        # client's, and the process exit code is not leaked as the HTTP status.
        assert err.message == "something went wrong"
        assert err.code == 500
        assert err.status == "Internal Server Error"
        assert err.body == {
            "type": "error",
            "status-code": 500,
            "status": "Internal Server Error",
            "result": {"message": "something went wrong"},
        }

    @pytest.mark.parametrize(
        ("stderr", "code", "status", "message"),
        [
            (
                'error: cannot find change with id "42"',
                404,
                "Not Found",
                'cannot find change with id "42"',
            ),
            (
                "error: stat /no/such: no such file or directory",
                404,
                "Not Found",
                "stat /no/such: no such file or directory",
            ),
            (
                'error: cannot start services: service "x" does not exist',
                400,
                "Bad Request",
                'cannot start services: service "x" does not exist',
            ),
            (
                "error: internal server explosion",
                500,
                "Internal Server Error",
                "internal server explosion",
            ),
        ],
    )
    def test_run_command_api_error_status_mapping(
        self,
        mock_subprocess: Mock,
        client: PebbleCliClient,
        stderr: str,
        code: int,
        status: str,
        message: str,
    ):
        """CLI stderr is classified into the HTTP status the socket client uses."""
        mock_subprocess.run.side_effect = subprocess.CalledProcessError(1, "cmd", stderr=stderr)

        with pytest.raises(ops.pebble.APIError) as exc_info:
            client._run_command(["test"])

        err = exc_info.value
        assert err.code == code
        assert err.status == status
        assert err.message == message
        assert err.body["result"]["message"] == message
        assert err.body["status-code"] == code

    def test_run_command_api_error_empty_stderr(
        self, mock_subprocess: Mock, client: PebbleCliClient
    ):
        """An error with no stderr still produces a usable message."""
        mock_subprocess.run.side_effect = subprocess.CalledProcessError(3, "cmd", stderr="")

        with pytest.raises(ops.pebble.APIError) as exc_info:
            client._run_command(["test"])

        assert "code 3" in exc_info.value.message
        assert exc_info.value.code == 500

    # The Pebble CLI word-wraps error messages before printing them (``fill(msg,
    # len("error: "))``), so anything longer than ~72 characters comes back split
    # across lines with continuation lines indented by seven spaces. The stderr
    # strings below were captured from a real Pebble v1.33.2 daemon.
    @pytest.mark.parametrize(
        ("stderr", "code", "message"),
        [
            # The wrap lands in the middle of "no such file or directory" -- the
            # exact phrase the not-found classifier matches on. Unwrapped this is
            # a 404; left wrapped it is an unclassifiable 500, which is the bug.
            (
                "error: stat /nonexistent/" + "a" * 42 + ": no such\n       file or directory",
                404,
                "stat /nonexistent/" + "a" * 42 + ": no such file or directory",
            ),
            # Wrapped at a point that happens to leave the phrase intact: the
            # status was already right here, but the message must still come back
            # without the line break and seven-space run.
            (
                "error: stat /nonexistent/" + "a" * 46 + ":\n       no such file or directory",
                404,
                "stat /nonexistent/" + "a" * 46 + ": no such file or directory",
            ),
            # Wrapped onto three lines, with the first break straight after "stat".
            (
                "error: stat\n       /nonexistent/"
                + "a" * 60
                + ":\n       no such file or directory",
                404,
                "stat /nonexistent/" + "a" * 60 + ": no such file or directory",
            ),
            # A wrapped layer-validation error. A 500 because this isn't reported by
            # "add", where any invalid layer is a 400, but the message must be clean.
            (
                'error: cannot parse layer YAML: cannot specify "service.name" label for\n'
                '       opentelemetry log target "tgt1"',
                500,
                'cannot parse layer YAML: cannot specify "service.name" label for '
                'opentelemetry log target "tgt1"',
            ),
            # A short message is not wrapped and must pass through unchanged.
            (
                'error: cannot start services: service "x" does not exist',
                400,
                'cannot start services: service "x" does not exist',
            ),
        ],
    )
    def test_run_command_api_error_unwraps_cli_word_wrap(
        self,
        mock_subprocess: Mock,
        client: PebbleCliClient,
        stderr: str,
        code: int,
        message: str,
    ):
        """The CLI's word-wrapping is undone before classifying and reporting."""
        mock_subprocess.run.side_effect = subprocess.CalledProcessError(1, "cmd", stderr=stderr)

        with pytest.raises(ops.pebble.APIError) as exc_info:
            client._run_command(["test"])

        err = exc_info.value
        # The socket client never produces a message containing a line break.
        assert "\n" not in err.message
        assert err.message == message
        assert err.code == code
        assert err.body["result"]["message"] == message

    def test_run_command_api_error_keeps_unrecognised_line_breaks(
        self, mock_subprocess: Mock, client: PebbleCliClient
    ):
        """A line that isn't a wrap continuation keeps its break."""
        # Only lines indented by exactly the width of "error: " are continuations;
        # anything else is output we don't recognise and pass through untouched
        # rather than risk mangling it.
        mock_subprocess.run.side_effect = subprocess.CalledProcessError(
            1, "cmd", stderr="error: first thing went wrong\nsecond thing went wrong"
        )

        with pytest.raises(ops.pebble.APIError) as exc_info:
            client._run_command(["test"])

        assert exc_info.value.message == "first thing went wrong\nsecond thing went wrong"

    def test_pull_wrapped_not_found_raises_path_error(
        self, mock_subprocess: Mock, client: PebbleCliClient
    ):
        """A wrapped not-found error still maps to PathError, not APIError.

        Regression test for the length-dependent failure: the wrap split the
        phrase ``_raise_path_error`` matches on, so a long enough path turned a
        ``PathError('not-found')`` into a bare ``APIError(500)``.
        """
        path = "/nonexistent/" + "a" * 42

        def fake_run(cmd, **kwargs):
            os.unlink(cmd[-1])
            raise subprocess.CalledProcessError(
                1, "cmd", stderr=f"error: stat {path}: no such\n       file or directory"
            )

        mock_subprocess.run.side_effect = fake_run

        with pytest.raises(ops.pebble.PathError) as exc_info:
            client.pull(path)

        assert exc_info.value.kind == "not-found"
        assert exc_info.value.message == f"stat {path}: no such file or directory"

    def test_run_command_file_not_found(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test handling of missing pebble binary."""
        mock_subprocess.run.side_effect = FileNotFoundError()

        with pytest.raises(ops.pebble.ConnectionError):
            client._run_command(["test"])

    def test_get_system_info(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test getting system information."""
        mock_subprocess.run.return_value.stdout = json.dumps(
            {"client": "v1.32.0", "server": "v1.32.0"}
        )

        info = client.get_system_info()

        # Mirror ops.pebble.Client, which returns the daemon (server) version.
        assert info.version == "v1.32.0"
        mock_subprocess.run.assert_called_once_with(
            ["mock-pebble", "version", "--format", "json"],
            input=None,
            capture_output=True,
            text=True,
            timeout=5.0,
            env=client._env,
            check=True,
        )

    def test_get_system_info_server_differs_from_client(
        self, mock_subprocess: Mock, client: PebbleCliClient
    ):
        """When client and server versions differ, the server version wins."""
        mock_subprocess.run.return_value.stdout = json.dumps(
            {"client": "v1.32.0", "server": "v1.30.1"}
        )

        info = client.get_system_info()

        assert info.version == "v1.30.1"

    def test_add_layer_string(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test adding a layer from string."""
        layer_yaml = "services:\n  test:\n    command: echo test"

        client.add_layer("test-layer", layer_yaml)

        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args[:3] == ["mock-pebble", "add", "test-layer"]
        assert len(call_args) == 4  # ... then the path of the layer

    def test_add_layer_with_combine(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test adding a layer with combine option."""
        layer_yaml = "services:\n  test:\n    command: echo test"

        client.add_layer("test-layer", layer_yaml, combine=True)

        call_args = mock_subprocess.run.call_args[0][0]
        assert "--combine" in call_args

    def test_get_plan(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test getting the current plan."""
        plan_data = {
            "services": {"test": {"command": "echo test"}},
            "checks": {},
            "log-targets": {},
        }
        mock_subprocess.run.return_value.stdout = json.dumps(plan_data)

        plan = client.get_plan()

        assert plan.services == plan_data["services"]
        assert plan.checks == plan_data["checks"]
        assert plan.log_targets == plan_data["log-targets"]

    def test_replan_services(
        self, mock_subprocess: Mock, client: PebbleCliClient, mocker: MockerFixture
    ):
        """Replan captures the real change id (via --no-wait) and waits."""
        mock_subprocess.run.return_value.stdout = "42"
        wait = mocker.patch.object(client, "wait_change")

        change_id = client.replan_services()

        assert change_id == ops.pebble.ChangeID("42")
        wait.assert_called_once()
        assert mock_subprocess.run.call_args[0][0] == [
            "mock-pebble",
            "replan",
            "--no-wait",
        ]

    def test_replan_services_no_wait(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test replanning services with no wait."""
        mock_subprocess.run.return_value.stdout = "Change 42 submitted"

        client.replan_services(timeout=0)

        call_args = mock_subprocess.run.call_args[0][0]
        assert "--no-wait" in call_args

    def test_get_services(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test getting services."""
        mock_subprocess.run.return_value.stdout = json.dumps(
            {
                "services": {
                    "service1": {
                        "name": "service1",
                        "startup": "enabled",
                        "current": "active",
                        "current-since": "2025-07-12T06:55:57Z",
                    },
                    "service2": {
                        "name": "service2",
                        "startup": "disabled",
                        "current": "inactive",
                    },
                }
            }
        )

        services = client.get_services()

        assert len(services) == 2
        by_name = {svc.name: svc for svc in services}
        assert by_name["service1"].startup == ops.pebble.ServiceStartup.ENABLED
        assert by_name["service1"].current == ops.pebble.ServiceStatus.ACTIVE
        assert by_name["service2"].startup == ops.pebble.ServiceStartup.DISABLED
        assert by_name["service2"].current == ops.pebble.ServiceStatus.INACTIVE

        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "services", "--format", "json"]

    def test_get_services_filtered(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test getting specific services by name."""
        # Pebble does the name filtering itself, so it only returns the match.
        mock_subprocess.run.return_value.stdout = json.dumps(
            {
                "services": {
                    "service1": {
                        "name": "service1",
                        "startup": "enabled",
                        "current": "active",
                    },
                }
            }
        )

        services = client.get_services(names=["service1"])

        assert len(services) == 1
        assert services[0].name == "service1"

        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == [
            "mock-pebble",
            "services",
            "service1",
            "--format",
            "json",
        ]

    def test_start_services(
        self, mock_subprocess: Mock, client: PebbleCliClient, mocker: MockerFixture
    ):
        """Test starting services."""
        mock_subprocess.run.return_value.stdout = "42"
        wait = mocker.patch.object(client, "wait_change")

        change_id = client.start_services(["service1", "service2"])

        assert change_id == ops.pebble.ChangeID("42")
        wait.assert_called_once()
        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == [
            "mock-pebble",
            "start",
            "service1",
            "service2",
            "--no-wait",
        ]

    def test_start_services_empty_list(self, client: PebbleCliClient):
        """An empty service list is the daemon's 400, as ops.pebble.Client reports it."""
        with pytest.raises(ops.pebble.APIError) as exc_info:
            client.start_services([])
        assert exc_info.value.code == 400
        assert exc_info.value.message == "must specify services for start action"

    @pytest.mark.parametrize(
        ("method", "action"),
        [("start_services", "start"), ("stop_services", "stop"), ("restart_services", "restart")],
    )
    def test_services_action_empty_list(self, client: PebbleCliClient, method: str, action: str):
        """Each service action names itself in the daemon's empty-list error."""
        with pytest.raises(ops.pebble.APIError) as exc_info:
            getattr(client, method)([])
        assert exc_info.value.code == 400
        assert exc_info.value.message == f"must specify services for {action} action"

    @pytest.mark.parametrize(
        "method",
        ["start_services", "stop_services", "restart_services"],
    )
    def test_services_action_rejects_str(
        self, mock_subprocess: Mock, client: PebbleCliClient, method: str
    ):
        """A bare string is a TypeError, not one service per character.

        Without the guard ops.pebble.Client has, ``start_services("svc")``
        would run ``pebble start s v c``.
        """
        with pytest.raises(TypeError, match=r"services must be of type Iterable\[str\], not str"):
            getattr(client, method)("service1")
        mock_subprocess.run.assert_not_called()

    @pytest.mark.parametrize(
        "method",
        ["start_services", "stop_services", "restart_services"],
    )
    def test_services_action_rejects_non_str_name(
        self, mock_subprocess: Mock, client: PebbleCliClient, method: str
    ):
        """A non-string service name is a TypeError rather than reaching argv."""
        with pytest.raises(TypeError, match="service names must be str, not int"):
            getattr(client, method)([1])
        mock_subprocess.run.assert_not_called()

    @pytest.mark.parametrize(
        "method",
        ["start_services", "stop_services", "restart_services"],
    )
    def test_services_action_timeout_and_delay_are_positional(
        self, mock_subprocess: Mock, client: PebbleCliClient, mocker: MockerFixture, method: str
    ):
        """``timeout`` and ``delay`` can be passed positionally, as in ops.pebble.Client."""
        mock_subprocess.run.return_value.stdout = "42"
        wait = mocker.patch.object(client, "wait_change")

        change_id = getattr(client, method)(["service1"], 60.0, 0.5)

        assert change_id == ops.pebble.ChangeID("42")
        wait.assert_called_once_with(ops.pebble.ChangeID("42"), timeout=60.0, delay=0.5)

    def test_services_action_delay_is_the_poll_interval(
        self, mock_subprocess: Mock, client: PebbleCliClient, mocker: MockerFixture
    ):
        """``delay`` is handed to wait_change, not slept before the action.

        ops.pebble.Client passes ``delay`` straight through to ``wait_change``
        as its polling interval; it must not become a sleep before the change
        is even submitted.
        """
        mock_subprocess.run.return_value.stdout = "42"
        wait = mocker.patch.object(client, "wait_change")
        sleep = mocker.patch("shimmer._client.time.sleep")

        client.start_services(["service1"], delay=5.0)

        sleep.assert_not_called()
        assert wait.call_args.kwargs["delay"] == 5.0

    def test_replan_services_delay_is_the_poll_interval(
        self, mock_subprocess: Mock, client: PebbleCliClient, mocker: MockerFixture
    ):
        """replan_services passes ``delay`` through to wait_change too."""
        mock_subprocess.run.return_value.stdout = "42"
        wait = mocker.patch.object(client, "wait_change")
        sleep = mocker.patch("shimmer._client.time.sleep")

        client.replan_services(60.0, 0.5)

        sleep.assert_not_called()
        wait.assert_called_once_with(ops.pebble.ChangeID("42"), timeout=60.0, delay=0.5)

    def test_stop_services(
        self, mock_subprocess: Mock, client: PebbleCliClient, mocker: MockerFixture
    ):
        """Test stopping services."""
        mock_subprocess.run.return_value.stdout = "42"
        wait = mocker.patch.object(client, "wait_change")

        change_id = client.stop_services(["service1"])

        assert change_id == ops.pebble.ChangeID("42")
        wait.assert_called_once()
        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "stop", "service1", "--no-wait"]

    def test_restart_services(
        self, mock_subprocess: Mock, client: PebbleCliClient, mocker: MockerFixture
    ):
        """Test restarting services."""
        mock_subprocess.run.return_value.stdout = "42"
        wait = mocker.patch.object(client, "wait_change")

        change_id = client.restart_services(["service1"])

        assert change_id == ops.pebble.ChangeID("42")
        wait.assert_called_once()
        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "restart", "service1", "--no-wait"]

    def test_send_signal_string(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test sending signal by string name."""
        client.send_signal("SIGHUP", ["service1"])

        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "signal", "HUP", "service1"]

    def test_send_signal_bare_name(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test sending signal by bare name without the 'SIG' prefix."""
        client.send_signal("HUP", ["service1"])

        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "signal", "HUP", "service1"]

    def test_send_signal_lowercase_name(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test sending signal by lowercase name."""
        client.send_signal("sighup", ["service1"])

        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "signal", "HUP", "service1"]

    def test_send_signal_invalid_name(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test that an invalid signal name raises ValueError."""
        with pytest.raises(ValueError, match="Invalid signal name"):
            client.send_signal("NOTASIGNAL", ["service1"])

    def test_send_signal_empty_list(self, client: PebbleCliClient):
        """An empty service list is the daemon's 400, as ops.pebble.Client reports it."""
        with pytest.raises(ops.pebble.APIError) as exc_info:
            client.send_signal("TERM", [])
        assert exc_info.value.code == 400
        assert exc_info.value.message == "must specify one or more services"

    def test_send_signal_rejects_str(self, mock_subprocess: Mock, client: PebbleCliClient):
        """A bare string is a TypeError, not one service per character."""
        with pytest.raises(TypeError, match=r"services must be of type Iterable\[str\], not str"):
            client.send_signal("TERM", "service1")
        mock_subprocess.run.assert_not_called()

    def test_send_signal_int(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test sending signal by number."""
        import signal

        client.send_signal(signal.SIGTERM, ["service1"])

        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "signal", "TERM", "service1"]

    def test_get_checks(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test getting check status."""
        mock_subprocess.run.return_value.stdout = json.dumps(
            {
                "checks": {
                    "check1": {
                        "name": "check1",
                        "level": "alive",
                        "status": "up",
                        "successes": 5,
                        "failures": 0,
                        "threshold": 3,
                        "change-id": "1",
                    },
                    "check2": {
                        "name": "check2",
                        "level": "ready",
                        "status": "down",
                        "successes": 0,
                        "failures": 3,
                        "threshold": 3,
                        "change-id": "2",
                    },
                }
            }
        )

        checks = client.get_checks()

        assert len(checks) == 2
        by_name = {check.name: check for check in checks}
        assert by_name["check1"].level == ops.pebble.CheckLevel.ALIVE
        assert by_name["check1"].status == ops.pebble.CheckStatus.UP
        # The JSON format exposes the richer detail that text parsing dropped.
        assert by_name["check1"].successes == 5
        assert by_name["check1"].threshold == 3
        assert by_name["check2"].failures == 3
        assert by_name["check2"].status == ops.pebble.CheckStatus.DOWN

    def test_get_checks_with_level(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test getting checks filtered by level."""
        mock_subprocess.run.return_value.stdout = json.dumps({"checks": {}})

        client.get_checks(level=ops.pebble.CheckLevel.ALIVE)

        call_args = mock_subprocess.run.call_args[0][0]
        assert "--level" in call_args
        assert "alive" in call_args
        assert call_args[-2:] == ["--format", "json"]

    def test_start_checks(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Starting checks returns those that were inactive (now started)."""
        # get_checks (called first) reports both checks inactive.
        mock_subprocess.run.return_value.stdout = json.dumps(
            {
                "checks": {
                    "check1": {
                        "name": "check1",
                        "status": "inactive",
                        "level": "alive",
                        "threshold": 3,
                    },
                    "check2": {
                        "name": "check2",
                        "status": "inactive",
                        "level": "alive",
                        "threshold": 3,
                    },
                }
            }
        )

        started = client.start_checks(["check1", "check2"])

        assert started == ["check1", "check2"]
        call_args = mock_subprocess.run.call_args[0][0]  # last call: start-checks
        assert call_args == ["mock-pebble", "start-checks", "check1", "check2"]

    def test_stop_checks(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Stopping checks returns those that were running (now stopped)."""
        # get_checks reports check1 running (status up), so stopping it changes it.
        mock_subprocess.run.return_value.stdout = json.dumps(
            {
                "checks": {
                    "check1": {
                        "name": "check1",
                        "status": "up",
                        "level": "alive",
                        "threshold": 3,
                    }
                }
            }
        )

        stopped = client.stop_checks(["check1"])

        assert stopped == ["check1"]
        call_args = mock_subprocess.run.call_args[0][0]  # last call: stop-checks
        assert call_args == ["mock-pebble", "stop-checks", "check1"]

    def test_list_files(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test listing files."""
        mock_subprocess.run.return_value.stdout = json.dumps(
            {
                "files": [
                    {
                        "path": "/path/bin",
                        "name": "bin",
                        "type": "directory",
                        "permissions": "755",
                        "last-modified": "2024-02-26T12:58:31Z",
                        "user-id": 0,
                        "user": "root",
                        "group-id": 0,
                        "group": "root",
                    },
                    {
                        "path": "/path/.pebble.state",
                        "name": ".pebble.state",
                        "type": "file",
                        "size": 830464,
                        "permissions": "600",
                        "last-modified": "2025-07-12T09:15:20Z",
                        "user-id": 1000,
                        "user": "ubuntu",
                        "group-id": 1000,
                        "group": "ubuntu",
                    },
                ]
            }
        )

        files = client.list_files("/path")

        assert len(files) == 2
        assert files[0].name == "bin"
        assert files[0].type == ops.pebble.FileType.DIRECTORY
        assert files[0].permissions == 0o755
        assert files[0].user == "root"
        assert files[0].group == "root"
        assert files[1].name == ".pebble.state"
        assert files[1].permissions == 0o0600
        assert files[1].size == 830464
        assert files[1].user == "ubuntu"
        assert files[1].group == "ubuntu"
        # The JSON format provides real numeric IDs (text output had none).
        assert files[1].user_id == 1000
        assert files[1].group_id == 1000

        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "ls", "/path", "--format", "json"]

    def test_list_files_with_pattern(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test listing files with pattern."""
        mock_subprocess.run.return_value.stdout = json.dumps(
            {
                "files": [
                    {
                        "path": "/path/bin",
                        "name": "bin",
                        "type": "directory",
                        "permissions": "755",
                        "last-modified": "2024-02-26T12:58:31Z",
                        "user": "root",
                        "group": "root",
                    },
                    {
                        "path": "/path/.pebble.txt",
                        "name": ".pebble.txt",
                        "type": "file",
                        "size": 12,
                        "permissions": "600",
                        "last-modified": "2025-07-12T09:15:20Z",
                        "user": "ubuntu",
                        "group": "ubuntu",
                    },
                ]
            }
        )

        files = client.list_files("/path", pattern="*.txt")

        assert len(files) == 1
        assert files[0].name == ".pebble.txt"

    @pytest.mark.parametrize(
        ("message", "code", "status"),
        [
            ('layer "a" already exists', 400, "Bad Request"),
            ('plan must define "command" for service "a"', 400, "Bad Request"),
            # "not found" here doesn't make it a 404.
            (
                'cannot parse layer YAML: cannot parse layer "a" section "services": yaml: '
                "unmarshal errors: line 3: field bogus not found in type plan.Service",
                400,
                "Bad Request",
            ),
            (
                "cannot insert sub-directory layer without 'inner' attribute set",
                500,
                "Internal Server Error",
            ),
            ("access denied (try with sudo)", 401, "Unauthorized"),
        ],
    )
    def test_add_layer_error(
        self,
        mock_subprocess: Mock,
        client: PebbleCliClient,
        message: str,
        code: int,
        status: str,
    ):
        """The status for a rejected layer doesn't depend on the message."""
        mock_subprocess.run.side_effect = subprocess.CalledProcessError(
            1, "cmd", stderr=f"error: {message}"
        )

        with pytest.raises(ops.pebble.APIError) as exc_info:
            client.add_layer("a", "")

        assert exc_info.value.code == code
        assert exc_info.value.status == status
        assert exc_info.value.message == message

    def test_add_layer_connection_error(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Failing to reach Pebble is not a problem with the layer."""
        mock_subprocess.run.side_effect = subprocess.CalledProcessError(
            1,
            "cmd",
            stderr='error: cannot communicate with server: Post "http://localhost/v1/layers": '
            'socket "/pebble/.pebble.socket" not found',
        )

        with pytest.raises(ops.pebble.ConnectionError):
            client.add_layer("a", "")

    @pytest.mark.parametrize(
        ("message", "code", "status"),
        [
            ("stat /x: no such file or directory", 404, "Not Found"),
            ("open /root: permission denied", 403, "Forbidden"),
            ("stat /etc/hostname/x: not a directory", 400, "Bad Request"),
            ('path must be absolute, got "rel"', 400, "Bad Request"),
            # Only the end of the message says what went wrong.
            ("stat /permission denied/x: no such file or directory", 404, "Not Found"),
            ("stat /not found/x: not a directory", 400, "Bad Request"),
            ("access denied (try with sudo)", 401, "Unauthorized"),
        ],
    )
    def test_list_files_error(
        self,
        mock_subprocess: Mock,
        client: PebbleCliClient,
        message: str,
        code: int,
        status: str,
    ):
        """Like ops.pebble.Client, list_files raises APIError rather than PathError."""
        mock_subprocess.run.side_effect = subprocess.CalledProcessError(
            1, "cmd", stderr=f"error: {message}"
        )

        with pytest.raises(ops.pebble.APIError) as exc_info:
            client.list_files("/x")

        assert exc_info.value.code == code
        assert exc_info.value.status == status
        assert exc_info.value.message == message

    def test_list_files_unnamed_owner(self, mock_subprocess: Mock, client: PebbleCliClient):
        """A user or group without a name is an empty string, as it is in the API."""
        mock_subprocess.run.return_value.stdout = json.dumps(
            {
                "files": [
                    {
                        "path": "/path/a",
                        "name": "a",
                        "type": "directory",
                        "permissions": "755",
                        "last-modified": "2024-02-26T12:58:31Z",
                        "user-id": 12345,
                        "group-id": 12345,
                    },
                ]
            }
        )

        (info,) = client.list_files("/path")

        assert info.user == ""
        assert info.group == ""

    def test_make_dir(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test creating directory."""
        client.make_dir("/path/newdir", make_parents=True, permissions=0o755)

        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args[:3] == ["mock-pebble", "mkdir", "/path/newdir"]
        assert "-p" in call_args
        assert "-m" in call_args

    def test_remove_path(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test removing path."""
        client.remove_path("/path/file", recursive=True)

        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "rm", "/path/file", "--recursive"]

    def _pull_writes(self, mock_subprocess: Mock, content: bytes) -> dict:
        """Make the mocked `pebble pull` write ``content`` to its target path.

        ``pull`` runs ``pebble pull <src> <tmp>``; we write to that temp path
        (the last CLI arg) so the returned handle reads real data. Captures the
        temp path so the test can assert it is unlinked afterwards.
        """
        captured: dict = {}

        def fake_run(cmd, **kwargs):
            captured["path"] = cmd[-1]
            with open(cmd[-1], "wb") as fh:
                fh.write(content)
            return Mock(returncode=0, stdout="", stderr="")

        mock_subprocess.run.side_effect = fake_run
        return captured

    def test_pull_text(self, mock_subprocess: Mock, client: PebbleCliClient):
        """pull() returns a readable text handle and cleans up the temp file."""
        captured = self._pull_writes(mock_subprocess, b"file content")

        result = client.pull("/path/file")

        content = result.read()
        assert content == "file content"
        assert isinstance(content, str)
        # The temp file is unlinked immediately; the handle still reads it.
        assert not os.path.exists(captured["path"])
        result.close()

    def test_pull_binary(self, mock_subprocess: Mock, client: PebbleCliClient):
        """pull(encoding=None) returns a readable binary handle."""
        captured = self._pull_writes(mock_subprocess, b"binary file content")

        result = client.pull("/path/file", encoding=None)

        content = result.read()
        assert content == b"binary file content"
        assert isinstance(content, bytes)
        assert not os.path.exists(captured["path"])
        result.close()

    def test_pull_missing_file_raises_path_error_and_cleans_up(
        self, mock_subprocess: Mock, client: PebbleCliClient
    ):
        """A failed pull raises PathError and leaves no temp file behind."""
        captured: dict = {}

        def fake_run(cmd, **kwargs):
            captured["path"] = cmd[-1]
            # The real `pebble pull` removes the destination when it fails, so
            # the cleanup path must tolerate the temp file already being gone.
            os.unlink(cmd[-1])
            raise subprocess.CalledProcessError(
                1, "cmd", stderr="error: stat /path/file: no such file or directory"
            )

        mock_subprocess.run.side_effect = fake_run

        with pytest.raises(ops.pebble.PathError) as exc_info:
            client.pull("/path/file")

        assert exc_info.value.kind == "not-found"
        assert not os.path.exists(captured["path"])

    def test_push_string(self, mock_subprocess: Mock, client: PebbleCliClient):
        """push() with a string encodes to bytes and passes a temp path to pebble."""
        client.push("/path/file", "content", make_dirs=True)

        call_args = mock_subprocess.run.call_args[0][0]
        # argv shape: [binary, "push", <tmp>, <dest>, flags...]
        assert call_args[0] == "mock-pebble"
        assert call_args[1] == "push"
        assert call_args[3] == "/path/file"
        assert call_args[4] == "-p"

    # --- FileTransferRunner (remote runner) tests ---

    @pytest.fixture
    def transfer_runner(self):
        """A mock FileTransferRunner for testing remote push/pull."""
        runner = Mock()
        runner.upload_temp = Mock(return_value="/remote/tmp/staged")
        runner.download_temp = Mock(return_value=b"remote content")
        runner.cleanup_temp = Mock()
        return runner

    @pytest.fixture
    def remote_client(self, transfer_runner):
        """PebbleCliClient backed by a mock FileTransferRunner."""
        return PebbleCliClient(pebble_binary="mock-pebble", runner=transfer_runner)

    def test_pull_text_remote_runner(self, remote_client, transfer_runner):
        """pull() via FileTransferRunner returns a StringIO wrapping the downloaded bytes."""
        result = remote_client.pull("/etc/hostname")

        content = result.read()
        assert content == "remote content"
        assert isinstance(content, str)
        # upload_temp used to create remote staging file
        transfer_runner.upload_temp.assert_called_once_with(b"")
        # pebble pull called with the staging path via transfer_runner.run
        call_args = transfer_runner.run.call_args[0][0]
        assert call_args == [
            "mock-pebble",
            "pull",
            "/etc/hostname",
            "/remote/tmp/staged",
        ]
        # download_temp fetches the result
        transfer_runner.download_temp.assert_called_once_with("/remote/tmp/staged")
        # cleanup called
        transfer_runner.cleanup_temp.assert_called_once_with("/remote/tmp/staged")

    def test_pull_binary_remote_runner(self, remote_client, transfer_runner):
        """pull(encoding=None) via FileTransferRunner returns a BytesIO."""
        result = remote_client.pull("/etc/hostname", encoding=None)

        content = result.read()
        assert content == b"remote content"
        assert isinstance(content, bytes)

    def test_pull_error_remote_runner_cleans_up(self, remote_client, transfer_runner):
        """A failed pull via FileTransferRunner still calls cleanup_temp."""
        transfer_runner.run.side_effect = subprocess.CalledProcessError(
            1,
            "cmd",
            stderr="error: stat /etc/hostname: not-found - open /remote/tmp/staged: no such file or directory",
        )

        with pytest.raises(ops.pebble.PathError):
            remote_client.pull("/etc/hostname")

        transfer_runner.cleanup_temp.assert_called_once_with("/remote/tmp/staged")

    def test_push_string_remote_runner(self, remote_client, transfer_runner):
        """push() via FileTransferRunner uploads content then calls pebble push."""
        remote_client.push("/etc/hosts", "127.0.0.1 localhost\n")

        transfer_runner.upload_temp.assert_called_once_with(b"127.0.0.1 localhost\n")
        call_args = transfer_runner.run.call_args[0][0]
        assert call_args == ["mock-pebble", "push", "/remote/tmp/staged", "/etc/hosts"]
        transfer_runner.cleanup_temp.assert_called_once_with("/remote/tmp/staged")

    def test_push_error_remote_runner_cleans_up(self, remote_client, transfer_runner):
        """A failed push via FileTransferRunner still calls cleanup_temp."""
        transfer_runner.run.side_effect = subprocess.CalledProcessError(
            1, "cmd", stderr="error: stat /nonexistent: no such file or directory"
        )

        with pytest.raises(ops.pebble.PathError):
            remote_client.push("/nonexistent/file", "content")

        transfer_runner.cleanup_temp.assert_called_once_with("/remote/tmp/staged")

    def test_push_cleanup_always_called(self, remote_client, transfer_runner):
        """cleanup_temp is called even when cleanup is the only thing left to do."""
        remote_client.push("/etc/hosts", b"content")

        transfer_runner.cleanup_temp.assert_called_once_with("/remote/tmp/staged")

    def test_add_layer_remote_runner(self, remote_client, transfer_runner):
        """add_layer() via FileTransferRunner stages the layer where the CLI runs."""
        remote_client.add_layer("label", "summary: café\n", combine=True)

        transfer_runner.upload_temp.assert_called_once_with("summary: café\n".encode())
        call_args = transfer_runner.run.call_args[0][0]
        assert call_args == ["mock-pebble", "add", "label", "/remote/tmp/staged", "--combine"]
        transfer_runner.cleanup_temp.assert_called_once_with("/remote/tmp/staged")

    def test_add_layer_error_remote_runner_cleans_up(self, remote_client, transfer_runner):
        """A failed add_layer via FileTransferRunner still calls cleanup_temp."""
        transfer_runner.run.side_effect = subprocess.CalledProcessError(
            1, "cmd", stderr='error: layer "label" already exists'
        )

        with pytest.raises(ops.pebble.APIError):
            remote_client.add_layer("label", "")

        transfer_runner.cleanup_temp.assert_called_once_with("/remote/tmp/staged")

    @pytest.mark.parametrize(
        ("op", "identities"),
        [
            (
                lambda client: client.replace_identities(
                    {"bob": {"access": "admin", "local": {"user-id": 42}}}
                ),
                {"bob": {"access": "admin", "local": {"user-id": 42}}},
            ),
            (lambda client: client.remove_identities(["bob"]), {"bob": None}),
        ],
    )
    def test_identities_remote_runner(self, remote_client, transfer_runner, op, identities):
        """Identities are staged where the CLI runs."""
        op(remote_client)

        (content,) = transfer_runner.upload_temp.call_args[0]
        assert yaml.safe_load(content) == {"identities": identities}
        call_args = transfer_runner.run.call_args[0][0]
        assert call_args == [
            "mock-pebble",
            "update-identities",
            "--from",
            "/remote/tmp/staged",
            "--replace",
        ]
        transfer_runner.cleanup_temp.assert_called_once_with("/remote/tmp/staged")

    def test_add_layer_runner_without_transfer(self):
        """A runner that can't transfer files gets a local file, removed afterwards."""
        runner = Mock(spec=["run", "popen"])
        seen = {}

        def run(argv, **kwargs):
            seen["path"] = argv[3]
            with open(argv[3], "rb") as f:
                seen["content"] = f.read()

        runner.run.side_effect = run
        PebbleCliClient(pebble_binary="mock-pebble", runner=runner).add_layer("label", "a: b")

        assert seen["content"] == b"a: b"
        assert not os.path.exists(seen["path"])

    def test_exec_simple(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test simple command execution."""
        mock_popen = Mock()
        mock_subprocess.Popen.return_value = mock_popen

        process = client.exec(["echo", "hello"])

        assert isinstance(process, ExecProcess)
        assert process.command == ["echo", "hello"]

    def test_exec_with_options(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test command execution with options."""
        mock_popen = Mock()
        mock_subprocess.Popen.return_value = mock_popen

        client.exec(
            ["echo", "hello"],
            service_context="myservice",
            environment={"VAR": "value"},
            working_dir="/tmp",
            timeout=10.0,
            user="testuser",
        )

        call_args = mock_subprocess.Popen.call_args[0][0]
        assert "--context" in call_args
        assert "myservice" in call_args
        assert "--env" in call_args
        assert "VAR=value" in call_args
        assert "-w" in call_args
        assert "/tmp" in call_args
        assert "--timeout" in call_args
        assert "10.0s" in call_args
        assert "--user" in call_args
        assert "testuser" in call_args

    @staticmethod
    def _changes_json() -> str:
        return json.dumps(
            {
                "changes": [
                    {
                        "id": "1",
                        "kind": "perform-check",
                        "summary": 'Perform HTTP check "demo-health"',
                        "status": "Error",
                        "tasks": [
                            {
                                "id": "1",
                                "kind": "perform-check",
                                "summary": 'Perform HTTP check "demo-health"',
                                "status": "Error",
                                "progress": {"label": "", "done": 1, "total": 1},
                                "spawn-time": "2025-07-12T06:49:22Z",
                                "ready-time": "2025-07-12T06:50:52Z",
                            }
                        ],
                        "ready": True,
                        "err": 'check "demo-health" failed',
                        "spawn-time": "2025-07-12T06:49:22Z",
                        "ready-time": "2025-07-12T06:50:52Z",
                    },
                    {
                        "id": "2",
                        "kind": "exec",
                        "summary": 'Execute command "echo"',
                        "status": "Doing",
                        "tasks": [],
                        "ready": False,
                        "spawn-time": "2025-07-12T06:49:22Z",
                    },
                ]
            }
        )

    def test_get_changes(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test getting changes."""
        mock_subprocess.run.return_value.stdout = self._changes_json()

        # Default select is IN_PROGRESS now (matching ops); pass ALL to see both.
        changes = client.get_changes(select=ops.pebble.ChangeState.ALL)

        assert len(changes) == 2
        assert changes[0].id == "1"
        assert changes[0].status == "Error"
        assert changes[0].summary == 'Perform HTTP check "demo-health"'
        # The JSON format restores fields the text parser had to fake.
        assert changes[0].kind == "perform-check"
        assert changes[0].err == 'check "demo-health" failed'
        assert len(changes[0].tasks) == 1
        assert changes[0].tasks[0].kind == "perform-check"
        assert changes[0].ready_time is not None
        assert changes[1].id == "2"
        assert changes[1].kind == "exec"
        assert changes[1].status == "Doing"
        assert changes[1].summary == 'Execute command "echo"'

        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "changes", "--format", "json"]

    def test_get_changes_select(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test that the select filter is applied client-side."""
        mock_subprocess.run.return_value.stdout = self._changes_json()
        ready = client.get_changes(select=ops.pebble.ChangeState.READY)
        assert [c.id for c in ready] == ["1"]

        mock_subprocess.run.return_value.stdout = self._changes_json()
        in_progress = client.get_changes(select=ops.pebble.ChangeState.IN_PROGRESS)
        assert [c.id for c in in_progress] == ["2"]

    def test_get_changes_for_service(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test that a service filter is passed through as a positional arg."""
        mock_subprocess.run.return_value.stdout = json.dumps({"changes": []})
        client.get_changes(service="demo-server")
        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == [
            "mock-pebble",
            "changes",
            "demo-server",
            "--format",
            "json",
        ]

    def test_get_change(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test getting a single change by ID via the tasks command."""
        mock_subprocess.run.return_value.stdout = json.dumps(
            {
                "id": "2",
                "kind": "exec",
                "summary": 'Execute command "echo"',
                "status": "Done",
                "tasks": [
                    {
                        "id": "2",
                        "kind": "exec",
                        "summary": 'Execute command "echo"',
                        "status": "Done",
                        "progress": {"label": "", "done": 1, "total": 1},
                        "spawn-time": "2025-07-12T06:49:22Z",
                        "ready-time": "2025-07-12T06:49:23Z",
                    }
                ],
                "ready": True,
                "spawn-time": "2025-07-12T06:49:22Z",
                "ready-time": "2025-07-12T06:49:23Z",
            }
        )

        change = client.get_change(ops.pebble.ChangeID("2"))

        assert change.id == "2"
        assert change.kind == "exec"
        assert len(change.tasks) == 1
        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "tasks", "2", "--format", "json"]

    @staticmethod
    def _change_json(*, ready: bool, change_id: str = "2") -> str:
        """Build a `pebble tasks <id> --format json` document."""
        return json.dumps(
            {
                "id": change_id,
                "kind": "exec",
                "summary": "Execute command",
                "status": "Done" if ready else "Doing",
                "tasks": [],
                "ready": ready,
                "spawn-time": "2025-07-12T06:49:22Z",
                "ready-time": "2025-07-12T06:49:23Z" if ready else None,
            }
        )

    def test_wait_change_returns_ready_change(
        self, mock_subprocess: Mock, client: PebbleCliClient
    ):
        """wait_change returns immediately when the change is already ready."""
        mock_subprocess.run.return_value.stdout = self._change_json(ready=True)

        change = client.wait_change(ops.pebble.ChangeID("2"), timeout=10.0)

        assert change.id == "2"
        assert change.ready

    def test_wait_change_timeout(self, mock_subprocess: Mock, client: PebbleCliClient):
        """wait_change raises TimeoutError when the change never becomes ready."""
        mock_subprocess.run.return_value.stdout = self._change_json(ready=False)

        with pytest.raises(ops.pebble.TimeoutError, match="timed out"):
            client.wait_change(ops.pebble.ChangeID("2"), timeout=0)

    def test_wait_change_polls_until_ready(self, mock_subprocess: Mock, client: PebbleCliClient):
        """wait_change keeps polling until the change reports ready."""
        not_ready = Mock(returncode=0, stderr="", stdout=self._change_json(ready=False))
        is_ready = Mock(returncode=0, stderr="", stdout=self._change_json(ready=True))
        mock_subprocess.run.side_effect = [not_ready, not_ready, is_ready]

        with patch("shimmer._client.time.sleep") as mock_sleep:
            change = client.wait_change(ops.pebble.ChangeID("2"), timeout=10.0, delay=0.01)

        assert change.ready
        assert mock_subprocess.run.call_count == 3
        assert mock_sleep.call_count == 2

    @staticmethod
    def _notice_dict(
        id: str,
        *,
        user_id: int | None = 1000,
        type: str = "custom",
        key: str = "example.com/foo",
        occurrences: int = 1,
        with_data: bool = True,
    ) -> dict[str, object]:
        """Build a notice mapping matching ``--format json`` output."""
        notice: dict[str, object] = {
            "id": id,
            "user-id": user_id,
            "type": type,
            "key": key,
            "first-occurred": "2025-07-16T03:08:13.5Z",
            "last-occurred": "2025-07-16T04:09:14.5Z",
            "last-repeated": "2025-07-16T03:08:13.5Z",
            "occurrences": occurrences,
            "expire-after": "168h0m0s",
        }
        if with_data:
            notice["last-data"] = {"a": "1", "b": "2"}
        return notice

    def test_get_notices(self, mock_subprocess: Mock, client: PebbleCliClient):
        """get_notices() parses the full JSON list in a single call."""
        mock_subprocess.run.return_value.stdout = json.dumps(
            {
                "notices": [
                    self._notice_dict(
                        "89",
                        user_id=None,  # public notices render user-id as null
                        type="change-update",
                        key="87",
                        occurrences=3,
                    ),
                    self._notice_dict("42", key="demo.example.com/test", occurrences=10),
                ]
            }
        )

        notices = client.get_notices()

        # A single JSON call returns full notices — no per-ID detail fetch.
        assert mock_subprocess.run.call_count == 1
        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "notices", "--format", "json"]
        assert len(notices) == 2
        assert notices[0].id == "89"
        assert notices[0].type == ops.pebble.NoticeType.CHANGE_UPDATE
        assert notices[0].key == "87"
        assert notices[0].user_id is None
        assert notices[0].occurrences == 3
        assert notices[1].id == "42"
        assert notices[1].type == ops.pebble.NoticeType.CUSTOM
        assert notices[1].key == "demo.example.com/test"
        assert notices[1].user_id == 1000
        assert notices[1].occurrences == 10
        assert notices[1].last_data == {"a": "1", "b": "2"}

    def test_get_notices_filters(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Type and key filters are passed as --type/--key flags, not positionally."""
        mock_subprocess.run.return_value.stdout = '{"notices":[]}'

        client.get_notices(types=[ops.pebble.NoticeType.CUSTOM], keys=["example.com/foo"])

        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args[call_args.index("--type") + 1] == "custom"
        assert call_args[call_args.index("--key") + 1] == "example.com/foo"

    def test_get_notices_empty(self, mock_subprocess: Mock, client: PebbleCliClient):
        """No matching notices returns an empty list."""
        mock_subprocess.run.return_value.stdout = '{"notices":[]}'

        assert client.get_notices() == []
        assert mock_subprocess.run.call_count == 1

    def test_get_notice(self, mock_subprocess: Mock, client: PebbleCliClient):
        """get_notice() parses the full JSON document into a typed Notice."""
        mock_subprocess.run.return_value.stdout = json.dumps(self._notice_dict("12"))

        notice = client.get_notice("12")

        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "notice", "12", "--format", "json"]
        assert notice.id == "12"
        assert notice.user_id == 1000
        assert notice.type == ops.pebble.NoticeType.CUSTOM
        assert notice.key == "example.com/foo"
        # Timestamps are real datetimes, and last_occurred is the parsed value
        # rather than a fabricated "now".
        assert notice.first_occurred == datetime.datetime(
            2025, 7, 16, 3, 8, 13, 500000, tzinfo=datetime.UTC
        )
        assert notice.last_occurred == datetime.datetime(
            2025, 7, 16, 4, 9, 14, 500000, tzinfo=datetime.UTC
        )
        assert notice.last_data == {"a": "1", "b": "2"}
        assert notice.expire_after == datetime.timedelta(hours=168)

    def test_notify(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test creating a notice."""
        mock_subprocess.run.return_value.stdout = "Recorded notice 90"

        notice_id = client.notify(
            ops.pebble.NoticeType.CUSTOM, "test.example/key", data={"msg": "test"}
        )

        assert notice_id == "90"
        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "notify", "test.example/key", "msg=test"]

    def test_notify_repeat_after(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test that repeat_after is rendered as a Pebble duration string."""
        mock_subprocess.run.return_value.stdout = "Recorded notice 91"

        client.notify(
            ops.pebble.NoticeType.CUSTOM,
            "test.example/key",
            repeat_after=datetime.timedelta(minutes=30),
        )

        call_args = mock_subprocess.run.call_args[0][0]
        assert "--repeat-after" in call_args
        # 30 minutes -> "1800.0s", a valid Go duration (not a bare "1800.0").
        assert call_args[call_args.index("--repeat-after") + 1] == "1800.0s"

    def test_notify_non_custom_raises_value_error(self, client: PebbleCliClient):
        """Test that non-custom notice types raise ValueError (not AssertionError)."""
        with pytest.raises(ValueError, match="Only custom notices are supported"):
            client.notify(ops.pebble.NoticeType.CHANGE_UPDATE, "some-key")

    def test_get_warnings(self, mock_subprocess: Mock, client: PebbleCliClient):
        """get_warnings maps `pebble warnings --format json` output to Warning."""
        mock_subprocess.run.return_value.stdout = json.dumps(
            {
                "warnings": [
                    {
                        "id": "1",
                        "user-id": None,
                        "type": "warning",
                        "key": "something is off",
                        "first-occurred": "2026-07-14T12:00:00Z",
                        "last-occurred": "2026-07-14T12:05:00Z",
                        "last-repeated": "2026-07-14T12:05:00Z",
                        "occurrences": 2,
                        "expire-after": "672h0m0s",
                        "repeat-after": "24h0m0s",
                    }
                ]
            }
        )

        warnings = client.get_warnings()

        assert len(warnings) == 1
        w = warnings[0]
        assert w.message == "something is off"
        assert w.first_added == datetime.datetime(2026, 7, 14, 12, 0, 0, tzinfo=datetime.UTC)
        assert w.last_added == datetime.datetime(2026, 7, 14, 12, 5, 0, tzinfo=datetime.UTC)
        assert w.last_shown is None
        assert w.expire_after == "672h0m0s"
        assert w.repeat_after == "24h0m0s"
        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "warnings", "--format", "json"]

    def test_get_warnings_all(self, mock_subprocess: Mock, client: PebbleCliClient):
        """WarningState.ALL passes --all through to the CLI."""
        mock_subprocess.run.return_value.stdout = json.dumps({"warnings": []})
        client.get_warnings(select=ops.pebble.WarningState.ALL)
        call_args = mock_subprocess.run.call_args[0][0]
        assert call_args == ["mock-pebble", "warnings", "--all", "--format", "json"]

    def test_get_warnings_empty(self, mock_subprocess: Mock, client: PebbleCliClient):
        """No warnings surfaces as an empty list, not an error."""
        mock_subprocess.run.return_value.stdout = json.dumps({"warnings": []})
        assert client.get_warnings() == []

    def test_ack_warnings_unsupported(self, client: PebbleCliClient):
        """`pebble okay` has no timestamp arg, so we can't preserve semantics."""
        with pytest.raises(NotImplementedError, match="timestamp"):
            client.ack_warnings(datetime.datetime.now(datetime.UTC))

    def test_abort_change_unsupported(self, client: PebbleCliClient):
        """The CLI has no abort command, so abort_change raises clearly."""
        with pytest.raises(NotImplementedError, match="abort"):
            client.abort_change(ops.pebble.ChangeID("1"))

    def test_get_identities(self, mock_subprocess: Mock, client: PebbleCliClient):
        """Test getting identities."""
        mock_subprocess.run.return_value.stdout = json.dumps(
            {
                "identities": {
                    "alice": {"access": "admin", "basic": {"password": "*****"}},
                    "bob": {"access": "metrics", "local": {"user-id": 1000}},
                    "charlie": {
                        "access": "read",
                        "basic": {"password": "*****"},
                        "local": {"user-id": 1001},
                    },
                }
            }
        )

        identities = client.get_identities()

        assert len(identities) == 3
        assert "alice" in identities
        assert identities["alice"].access == "admin"
        assert identities["alice"].basic is not None
        assert identities["alice"].basic.password == "*****"
        assert identities["alice"].local is None
        assert identities["bob"].access == "metrics"
        assert identities["bob"].basic is None
        assert identities["bob"].local is not None
        # The JSON format carries the real local user-id (text output faked it).
        assert identities["bob"].local.user_id == 1000
        assert identities["charlie"].access == "read"
        assert identities["charlie"].basic is not None
        assert identities["charlie"].basic.password == "*****"
        assert identities["charlie"].local is not None
        assert identities["charlie"].local.user_id == 1001

    def _capture_from_file(self, mock_subprocess: Mock) -> dict:
        """Make the mocked CLI capture the YAML written to its ``--from`` file.

        ``replace_identities``/``remove_identities`` write a temp YAML file and
        pass it via ``--from``; the file is deleted when the call returns, so we
        read it back inside the mock to assert on its parsed contents.
        """
        captured: dict = {}

        def fake_run(cmd, **kwargs):
            path = cmd[cmd.index("--from") + 1]
            with open(path) as f:
                captured["data"] = yaml.safe_load(f)
            return Mock(returncode=0, stdout="", stderr="")

        mock_subprocess.run.side_effect = fake_run
        return captured

    def test_replace_identities(self, mock_subprocess: Mock, client: PebbleCliClient):
        """replace_identities writes the identities as YAML and uses --replace."""
        captured = self._capture_from_file(mock_subprocess)

        client.replace_identities({"alice": {"access": "admin", "local": {"user-id": 1000}}})

        cmd = mock_subprocess.run.call_args[0][0]
        assert cmd[:3] == ["mock-pebble", "update-identities", "--from"]
        assert cmd[-1] == "--replace"
        assert captured["data"] == {
            "identities": {"alice": {"access": "admin", "local": {"user-id": 1000}}}
        }

    def test_replace_identities_accepts_identity_objects(
        self, mock_subprocess: Mock, client: PebbleCliClient
    ):
        """An Identity object is serialised via to_dict()."""
        captured = self._capture_from_file(mock_subprocess)

        identity = ops.pebble.Identity.from_dict({"access": "read", "local": {"user-id": 42}})
        client.replace_identities({"bob": identity})

        assert captured["data"]["identities"]["bob"]["access"] == "read"
        assert captured["data"]["identities"]["bob"]["local"]["user-id"] == 42

    def test_remove_identities(self, mock_subprocess: Mock, client: PebbleCliClient):
        """remove_identities maps each name to null and replaces."""
        captured = self._capture_from_file(mock_subprocess)

        client.remove_identities(["alice", "bob"])

        cmd = mock_subprocess.run.call_args[0][0]
        assert cmd[:2] == ["mock-pebble", "update-identities"]
        assert "--replace" in cmd
        assert captured["data"] == {"identities": {"alice": None, "bob": None}}


class TestRunnerInjection:
    """Tests for the pluggable runner protocol."""

    def test_injected_runner_receives_full_argv_and_env(self):
        """An injected runner sees the full pebble argv (binary + subcommand) and env."""
        from unittest.mock import MagicMock

        from shimmer import LocalSubprocessRunner, Runner

        captured: dict = {}

        class FakeRunner:
            def run(self, argv, *, input=None, timeout=None, env=None, check=True):
                captured["argv"] = argv
                captured["env"] = env
                result = MagicMock()
                result.stdout = json.dumps({"client": "v1.2.3", "server": "v1.2.3"})
                result.stderr = ""
                result.returncode = 0
                return result

            def popen(self, argv, *, stdin, stdout, stderr, text, env=None):  # pragma: no cover
                raise NotImplementedError

        client = PebbleCliClient(pebble_binary="my-pebble", runner=FakeRunner())
        info = client.get_system_info()

        assert info.version == "v1.2.3"
        assert captured["argv"] == ["my-pebble", "version", "--format", "json"]
        assert captured["env"] is client._env

        # Structural check: FakeRunner satisfies the Runner protocol.
        assert isinstance(FakeRunner(), Runner)
        # LocalSubprocessRunner also satisfies it.
        assert isinstance(LocalSubprocessRunner(), Runner)

    def test_default_runner_is_local_subprocess(self):
        """When no runner is provided, a LocalSubprocessRunner is used."""
        from shimmer import LocalSubprocessRunner

        client = PebbleCliClient()
        assert isinstance(client._runner, LocalSubprocessRunner)

    def test_injected_runner_popen_path(self):
        """An injected runner's popen() is called for the exec/streaming path."""
        from unittest.mock import MagicMock

        captured: dict = {}

        class FakeRunner:
            def run(
                self, argv, *, input=None, timeout=None, env=None, check=True
            ):  # pragma: no cover
                raise NotImplementedError

            def popen(self, argv, *, stdin, stdout, stderr, text, env=None):
                captured["argv"] = argv
                captured["env"] = env
                proc = MagicMock()
                proc.stdin = None
                proc.stdout = MagicMock()
                proc.stderr = MagicMock()
                return proc

        client = PebbleCliClient(pebble_binary="my-pebble", runner=FakeRunner())
        client.exec(["echo", "hello"])

        assert captured["argv"][0] == "my-pebble"
        assert "exec" in captured["argv"]
        assert "echo" in captured["argv"]
        assert "hello" in captured["argv"]
        assert captured["env"] is client._env


class TestCompatibilityWithOpsPebble:
    """Tests to ensure compatibility with ops.pebble.Client interface."""

    @pytest.fixture
    def client(self):
        """Create a client for compatibility testing."""
        return PebbleCliClient(pebble_binary="echo")  # Use echo as mock pebble

    def test_has_all_required_methods(self, client: PebbleCliClient):
        """Test that client has all the required methods from ops.pebble.Client."""
        required_methods = [
            "get_system_info",
            "add_layer",
            "get_plan",
            "replan_services",
            "get_services",
            "start_services",
            "stop_services",
            "restart_services",
            "autostart_services",
            "send_signal",
            "get_checks",
            "start_checks",
            "stop_checks",
            "list_files",
            "make_dir",
            "remove_path",
            "pull",
            "push",
            "exec",
            "get_changes",
            "get_change",
            "abort_change",
            "wait_change",
            "get_notices",
            "get_notice",
            "notify",
            "get_warnings",
            "ack_warnings",
            "get_identities",
            "replace_identities",
            "remove_identities",
        ]

        for method in required_methods:
            assert hasattr(client, method), f"Missing method: {method}"
            assert callable(getattr(client, method)), f"Method not callable: {method}"

    def test_satisfies_pebble_client_protocol(self, client: PebbleCliClient):
        """The client must implement every method of PebbleClientProtocol.

        Derived dynamically from the protocol so a method added there (e.g.
        abort_change) can't silently go unimplemented on PebbleCliClient.
        """
        from shimmer._protocol import PebbleClientProtocol

        protocol_methods = {
            name
            for name in dir(PebbleClientProtocol)
            if not name.startswith("_") and callable(getattr(PebbleClientProtocol, name, None))
        }
        assert protocol_methods, "no protocol methods discovered"
        missing = [m for m in sorted(protocol_methods) if not hasattr(client, m)]
        assert not missing, f"client does not satisfy protocol; missing: {missing}"

    def test_method_signatures_compatible(self, client: PebbleCliClient):
        """Test that method signatures are compatible with ops.pebble.Client."""

        # Test a few key methods have compatible signatures
        exec_sig = inspect.signature(client.exec)
        exec_params = list(exec_sig.parameters.keys())

        expected_exec_params = [
            "command",
            "service_context",
            "environment",
            "working_dir",
            "timeout",
            "user_id",
            "user",
            "group_id",
            "group",
            "stdin",
            "stdout",
            "stderr",
            "encoding",
            "combine_stderr",
        ]

        for param in expected_exec_params:
            assert param in exec_params, f"Missing parameter in exec(): {param}"

    @patch("shimmer._process.subprocess.run")
    def test_error_handling_compatibility(self, mock_run: Mock, client: PebbleCliClient):
        """Test that errors are raised in a compatible way."""
        mock_run.side_effect = subprocess.CalledProcessError(
            1, "cmd", stderr='error: cannot find change with id "1"'
        )

        with pytest.raises(ops.pebble.APIError) as exc_info:
            client.get_system_info()

        # Mirrors what ops.pebble.Client would raise for the same not-found
        # error: HTTP 404 (not the process exit code) and the daemon's message.
        assert isinstance(exc_info.value, ops.pebble.APIError)
        assert exc_info.value.code == 404
        assert exc_info.value.status == "Not Found"
        assert exc_info.value.message == 'cannot find change with id "1"'

        mock_run.side_effect = FileNotFoundError()

        with pytest.raises(ops.pebble.ConnectionError):
            client.get_system_info()

        mock_run.side_effect = subprocess.TimeoutExpired("cmd", 5.0)

        with pytest.raises(ops.pebble.TimeoutError):
            client.get_system_info()


class TestEdgeCases:
    """Test edge cases and error conditions."""

    @pytest.fixture
    def client(self):
        """Create a test client."""
        return PebbleCliClient(pebble_binary="mock-pebble")

    def test_empty_service_lists(self, client: PebbleCliClient):
        """Empty service lists raise APIError 400, as ops.pebble.Client does."""
        for call in (
            lambda: client.start_services([]),
            lambda: client.stop_services([]),
            lambda: client.restart_services([]),
            lambda: client.send_signal("TERM", []),
        ):
            with pytest.raises(ops.pebble.APIError) as exc_info:
                call()
            assert exc_info.value.code == 400

    def test_empty_check_lists(self, client: PebbleCliClient):
        """Empty check lists raise APIError 400, as ops.pebble.Client does."""
        for method, action in (("start_checks", "start"), ("stop_checks", "stop")):
            with pytest.raises(ops.pebble.APIError) as exc_info:
                getattr(client, method)([])
            assert exc_info.value.code == 400
            assert exc_info.value.message == f"must specify checks for {action} action"

    @pytest.mark.parametrize("method", ["start_checks", "stop_checks"])
    def test_check_lists_reject_str(self, client: PebbleCliClient, method: str):
        """A bare string is a TypeError, not one check per character."""
        with pytest.raises(TypeError, match=r"checks must be of type Iterable\[str\], not str"):
            getattr(client, method)("check1")

    @pytest.mark.parametrize("method", ["start_checks", "stop_checks"])
    def test_check_lists_reject_non_str_name(self, client: PebbleCliClient, method: str):
        """A non-string check name is a TypeError rather than reaching argv."""
        with pytest.raises(TypeError, match="check names must be str, not int"):
            getattr(client, method)([1])

    @patch("shimmer._process.subprocess.run")
    def test_malformed_output_parsing(self, mock_run: Mock, client: PebbleCliClient):
        """Test graceful handling of malformed output."""
        mock_run.return_value.stdout = ""

        services = client.get_services()
        assert services == []

        checks = client.get_checks()
        assert checks == []

    def test_file_operations_with_different_types(self, client: PebbleCliClient):
        """Test file operations with different content types."""
        with patch("shimmer._process.subprocess.run") as mock_run:
            mock_run.return_value.stdout = "test content"
            with patch("tempfile.NamedTemporaryFile"):
                client.push("/path/file", "string content")
            with patch("tempfile.NamedTemporaryFile"):
                client.push("/path/file", b"bytes content")
            string_io = io.StringIO("file content")
            with patch("tempfile.NamedTemporaryFile"):
                client.push("/path/file", string_io)


if __name__ == "__main__":
    pytest.main([__file__])
