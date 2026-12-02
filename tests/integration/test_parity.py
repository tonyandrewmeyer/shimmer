#! /usr/bin/env python

"""Parity tests: shimmer (CLI) must behave exactly like ops.pebble.Client.

Each test applies the same operation to two identical Pebble daemons -- one
driven by :class:`ops.pebble.Client` over its socket, one by
:class:`shimmer.PebbleCliClient` via the CLI -- and asserts the observable
results match. See :mod:`conftest` for the twin-daemon fixture and the
normalisation/comparison helpers.

Where a test is marked ``xfail`` it documents a real, known divergence between
shimmer and ops.pebble.Client (not a flaky test); see the reason string.
"""

from __future__ import annotations

import os
import signal
import socket
import time
from typing import TYPE_CHECKING, ClassVar
from unittest import mock

import ops
import pytest

from shimmer import PebbleCliClient

from .conftest import (
    Twins,
    assert_parity,
    assert_same_api_error,
    assert_same_exception,
    assert_same_outcome,
    both_results,
    wait_until_ready,
)

if TYPE_CHECKING:
    import pathlib

pytestmark = pytest.mark.integration


# A second layer used by mutation tests, identical for both daemons.
EXTRA_LAYER = """\
summary: Dynamic test layer
services:
  dynamic-service:
    override: replace
    command: echo "dynamic service"
    startup: disabled
"""


class TestSystemParity:
    def test_get_system_info(self, twins: Twins):
        s, c = both_results(twins, lambda cl: cl.get_system_info())
        assert_parity(s, c)


class TestLayerParity:
    def test_get_plan(self, twins: Twins):
        s, c = both_results(twins, lambda cl: cl.get_plan())
        assert_parity(s, c)

    def test_add_layer(self, twins: Twins):
        for client in twins.both:
            client.add_layer("dynamic", EXTRA_LAYER)
        s, c = both_results(twins, lambda cl: cl.get_plan())
        assert_parity(s, c)
        assert "dynamic-service" in c.services

    def test_add_layer_combine(self, twins: Twins):
        override = """\
summary: override
services:
  test-service:
    override: merge
    environment:
      ADDED: "1"
"""
        for client in twins.both:
            client.add_layer("test", override, combine=True)
        s, c = both_results(twins, lambda cl: cl.get_plan())
        assert_parity(s, c)


class TestServiceParity:
    def test_get_services(self, twins: Twins):
        s, c = both_results(twins, lambda cl: cl.get_services())
        assert_parity(s, c)

    def test_get_services_named(self, twins: Twins):
        s, c = both_results(twins, lambda cl: cl.get_services(["test-service"]))
        assert_parity(s, c)

    def test_start_services(self, twins: Twins):
        # The change id is non-deterministic in form but both must return a str.
        for client in twins.both:
            change_id = client.start_services(["test-service"])
            assert isinstance(change_id, str) and change_id
        s, c = both_results(twins, lambda cl: cl.get_services(["test-service"]))
        assert_parity(s, c)
        assert c[0].current == ops.pebble.ServiceStatus.ACTIVE

    def test_stop_services(self, twins: Twins):
        for client in twins.both:
            client.start_services(["test-service"])
        for client in twins.both:
            client.stop_services(["test-service"])
        s, c = both_results(twins, lambda cl: cl.get_services(["test-service"]))
        assert_parity(s, c)
        assert c[0].current == ops.pebble.ServiceStatus.INACTIVE

    def test_restart_services(self, twins: Twins):
        for client in twins.both:
            client.start_services(["test-service"])
        for client in twins.both:
            client.restart_services(["test-service"])
        s, c = both_results(twins, lambda cl: cl.get_services(["test-service"]))
        assert_parity(s, c)
        assert c[0].current == ops.pebble.ServiceStatus.ACTIVE

    def test_start_returns_matching_change_id(self, twins_no_checks: Twins):
        # In no-wait mode (timeout=0) shimmer can parse the real change id from
        # the CLI, so it matches the socket client's id on lockstep daemons.
        s = twins_no_checks.socket.start_services(["test-service"], timeout=0)
        c = twins_no_checks.cli.start_services(["test-service"], timeout=0)
        assert str(s) == str(c)

    def test_start_returns_real_change_id_when_waiting(self, twins_no_checks: Twins):
        # Default (waiting) mode must still return the real change id.
        s = twins_no_checks.socket.start_services(["test-service"])
        c = twins_no_checks.cli.start_services(["test-service"])
        assert str(s) == str(c) != "?"

    def test_autostart_no_default_services(self, twins: Twins):
        # test-service is startup: disabled, so there is nothing to autostart;
        # both clients must raise APIError("no default services").
        assert_same_outcome(twins, lambda cl: cl.autostart_services(timeout=0))

    def test_start_services_positional_timeout_and_delay(self, twins_no_checks: Twins):
        # ops.pebble.Client takes timeout and delay positionally, so the same
        # call must work on both clients.
        s = twins_no_checks.socket.start_services(["test-service"], 0, 0.5)
        c = twins_no_checks.cli.start_services(["test-service"], 0, 0.5)
        assert str(s) == str(c)

    @pytest.mark.parametrize("method", ["start_services", "stop_services", "restart_services"])
    def test_services_action_empty_list(self, twins: Twins, method: str):
        # ops.pebble.Client posts the empty list and surfaces the daemon's 400;
        # shimmer must raise the same APIError rather than a ValueError.
        assert_same_api_error(twins, lambda cl: getattr(cl, method)([], 0))

    @pytest.mark.parametrize("method", ["start_services", "stop_services", "restart_services"])
    def test_services_action_rejects_str(self, twins: Twins, method: str):
        # A bare string must be a TypeError on both, not one service per
        # character (which the CLI would happily act on).
        socket_exc, cli_exc = assert_same_exception(
            twins, lambda cl: getattr(cl, method)("test-service", 0)
        )
        assert isinstance(cli_exc, TypeError)
        assert str(cli_exc) == str(socket_exc)

    @pytest.mark.parametrize("method", ["start_services", "stop_services", "restart_services"])
    def test_services_action_rejects_non_str_name(self, twins: Twins, method: str):
        socket_exc, cli_exc = assert_same_exception(twins, lambda cl: getattr(cl, method)([1], 0))
        assert isinstance(cli_exc, TypeError)
        assert str(cli_exc) == str(socket_exc)

    def test_send_signal_empty_list(self, twins: Twins):
        assert_same_api_error(twins, lambda cl: cl.send_signal("SIGCONT", []))

    def test_send_signal_rejects_str(self, twins: Twins):
        socket_exc, cli_exc = assert_same_exception(
            twins, lambda cl: cl.send_signal("SIGCONT", "test-service")
        )
        assert isinstance(cli_exc, TypeError)
        assert str(cli_exc) == str(socket_exc)

    def test_send_signal(self, twins: Twins):
        for client in twins.both:
            client.start_services(["test-service"])
        time.sleep(0.5)
        for client in twins.both:
            # SIGCONT is a no-op for a running `sleep`, so the service stays up
            # on both sides and we compare the resulting (unchanged) state.
            client.send_signal(signal.SIGCONT, ["test-service"])
        s, c = both_results(twins, lambda cl: cl.get_services(["test-service"]))
        assert_parity(s, c)


class TestCheckParity:
    def test_get_checks(self, twins: Twins):
        s, c = both_results(twins, lambda cl: cl.get_checks())
        assert_parity(s, c)

    def test_get_checks_named(self, twins: Twins):
        s, c = both_results(twins, lambda cl: cl.get_checks(names=["test-check"]))
        assert_parity(s, c)

    def test_start_checks_readback(self, twins: Twins):
        # The resulting check state must match, regardless of the return value.
        for client in twins.both:
            client.start_checks(["test-check"])
        s, c = both_results(twins, lambda cl: cl.get_checks(names=["test-check"]))
        assert_parity(s, c)

    def test_stop_checks_readback(self, twins: Twins):
        for client in twins.both:
            client.stop_checks(["test-check"])
        s, c = both_results(twins, lambda cl: cl.get_checks(names=["test-check"]))
        assert_parity(s, c)

    def test_start_checks_return_value(self, twins: Twins):
        # test-check is already running, so nothing changes -> both return [].
        s, c = both_results(twins, lambda cl: cl.start_checks(["test-check"]))
        assert s == c


class TestCheckActionArgumentParity:
    @pytest.mark.parametrize("method", ["start_checks", "stop_checks"])
    def test_checks_action_empty_list(self, twins: Twins, method: str):
        assert_same_api_error(twins, lambda cl: getattr(cl, method)([]))

    @pytest.mark.parametrize("method", ["start_checks", "stop_checks"])
    def test_checks_action_rejects_str(self, twins: Twins, method: str):
        socket_exc, cli_exc = assert_same_exception(
            twins, lambda cl: getattr(cl, method)("test-check")
        )
        assert isinstance(cli_exc, TypeError)
        assert str(cli_exc) == str(socket_exc)

    @pytest.mark.parametrize("method", ["start_checks", "stop_checks"])
    def test_checks_action_rejects_non_str_name(self, twins: Twins, method: str):
        socket_exc, cli_exc = assert_same_exception(twins, lambda cl: getattr(cl, method)([1]))
        assert isinstance(cli_exc, TypeError)
        assert str(cli_exc) == str(socket_exc)


class TestFileParity:
    def test_push_pull_text(self, twins: Twins):
        content = "Hello from parity test!\n"
        for client in twins.both:
            client.push("/tmp/parity_text.txt", content)
        s, c = both_results(twins, lambda cl: cl.pull("/tmp/parity_text.txt").read())
        assert s == c == content

    def test_push_pull_binary(self, twins: Twins):
        content = b"\x00\x01\x02\x03\xff\xfe\xfd"
        for client in twins.both:
            client.push("/tmp/parity_bin", content)
        s, c = both_results(twins, lambda cl: cl.pull("/tmp/parity_bin", encoding=None).read())
        assert s == c == content

    def test_list_files(self, twins: Twins):
        for client in twins.both:
            client.push("/tmp/parity_ls/a.txt", "a", make_dirs=True)
            client.push("/tmp/parity_ls/b.txt", "b", make_dirs=True)
        # last_modified is volatile and dropped by normalize().
        s, c = both_results(twins, lambda cl: cl.list_files("/tmp/parity_ls"))
        assert_parity(s, c)

    def test_list_files_pattern(self, twins: Twins):
        for client in twins.both:
            client.push("/tmp/parity_glob/keep.log", "x", make_dirs=True)
            client.push("/tmp/parity_glob/skip.txt", "y", make_dirs=True)
        s, c = both_results(twins, lambda cl: cl.list_files("/tmp/parity_glob", pattern="*.log"))
        assert_parity(s, c)

    @pytest.mark.parametrize(
        "pattern", ["[!x]pp", "[^x]pp", "st\\*r", "*pp", "a/b", "app", "", "[z-a]pp", "?pp"]
    )
    def test_list_files_pattern_syntax(self, twins: Twins, tmp_path: pathlib.Path, pattern: str):
        for name in ("app", "xpp", "!pp", "st*r", "star"):
            (tmp_path / "ls" / name).mkdir(parents=True)
        s, c = both_results(twins, lambda cl: cl.list_files(tmp_path / "ls", pattern=pattern))
        assert_parity(s, c)

    def test_list_files_pattern_on_file(self, twins: Twins, tmp_path: pathlib.Path):
        (tmp_path / "app").touch()
        for pattern in ("a*", "z*"):
            s, c = both_results(
                twins, lambda cl, p=pattern: cl.list_files(tmp_path / "app", pattern=p)
            )
            assert_parity(s, c)

    def test_make_dir(self, twins: Twins):
        for client in twins.both:
            client.make_dir("/tmp/parity_mkdir/sub", make_parents=True)
        s, c = both_results(twins, lambda cl: cl.list_files("/tmp/parity_mkdir", itself=True))
        assert_parity(s, c)

    def test_remove_path(self, twins: Twins):
        for client in twins.both:
            client.push("/tmp/parity_rm.txt", "bye")
            client.remove_path("/tmp/parity_rm.txt")
        s, c = both_results(twins, lambda cl: cl.list_files("/tmp"))
        # Both should agree the file is gone; comparing /tmp listings is heavy,
        # so just assert neither lists it.
        assert "parity_rm.txt" not in {f.name for f in c}
        assert "parity_rm.txt" not in {f.name for f in s}


class TestExecParity:
    def test_exec_simple(self, twins: Twins):
        s, c = both_results(twins, lambda cl: cl.exec(["echo", "hello world"]).wait_output())
        assert s == c

    def test_exec_environment(self, twins: Twins):
        op = lambda cl: cl.exec(  # noqa: E731
            ["sh", "-c", 'echo "$TEST_VAR"'],
            environment={"TEST_VAR": "value"},
        ).wait_output()
        s, c = both_results(twins, op)
        assert s == c

    def test_exec_working_dir(self, twins: Twins):
        s, c = both_results(twins, lambda cl: cl.exec(["pwd"], working_dir="/tmp").wait_output())
        assert s == c

    def test_exec_stdin(self, twins: Twins):
        s, c = both_results(twins, lambda cl: cl.exec(["cat"], stdin="piped\n").wait_output())
        assert s == c

    def test_exec_failure(self, twins: Twins):
        op = lambda cl: cl.exec(["false"]).wait_output()  # noqa: E731
        socket_exc, cli_exc = assert_same_exception(twins, op)
        assert isinstance(socket_exc, ops.pebble.ExecError)
        assert isinstance(cli_exc, ops.pebble.ExecError)
        assert socket_exc.exit_code == cli_exc.exit_code
        assert socket_exc.command == cli_exc.command


class TestChangeParity:
    # These use the check-free fixture so the only change is the one we drive;
    # the BASE_LAYER check would otherwise spawn recurring perform-check changes
    # at different moments on each daemon. timeout=0 gives shimmer the real
    # change id (see TestServiceParity).

    def test_get_changes_ready(self, twins_no_checks: Twins):
        # Equalise the filter explicitly: with the change complete, select=READY
        # returns the single start change on both sides.
        for client in twins_no_checks.both:
            change_id = client.start_services(["test-service"], timeout=0)
            wait_until_ready(client, change_id)
        s, c = both_results(
            twins_no_checks,
            lambda cl: cl.get_changes(select=ops.pebble.ChangeState.READY),
        )
        assert_parity(s, c)

    def test_get_changes_default_select(self, twins_no_checks: Twins):
        for client in twins_no_checks.both:
            change_id = client.start_services(["test-service"], timeout=0)
            wait_until_ready(client, change_id)
        # Default select=IN_PROGRESS, so a completed change yields [] on both.
        s, c = both_results(twins_no_checks, lambda cl: cl.get_changes())
        assert_parity(s, c)

    def test_wait_change(self, twins_no_checks: Twins):
        socket_id = twins_no_checks.socket.start_services(["test-service"], timeout=0)
        cli_id = twins_no_checks.cli.start_services(["test-service"], timeout=0)
        s = twins_no_checks.socket.wait_change(socket_id, timeout=10.0)
        c = twins_no_checks.cli.wait_change(cli_id, timeout=10.0)
        assert s.ready and c.ready
        assert_parity(s, c)

    def test_get_change_by_id(self, twins_no_checks: Twins):
        socket_id = twins_no_checks.socket.start_services(["test-service"], timeout=0)
        cli_id = twins_no_checks.cli.start_services(["test-service"], timeout=0)
        wait_until_ready(twins_no_checks.socket, socket_id)
        wait_until_ready(twins_no_checks.cli, cli_id)
        s = twins_no_checks.socket.get_change(socket_id)
        c = twins_no_checks.cli.get_change(cli_id)
        assert_parity(s, c)


class TestNoticeParity:
    def test_notify_and_get_notices(self, twins: Twins):
        for client in twins.both:
            client.notify(
                ops.pebble.NoticeType.CUSTOM,
                "shimmer.test/parity",
                data={"hello": "world"},
            )
        s, c = both_results(twins, lambda cl: cl.get_notices())
        assert_parity(s, c)

    def test_get_notice_by_id(self, twins: Twins):
        socket_id = twins.socket.notify(
            ops.pebble.NoticeType.CUSTOM, "shimmer.test/byid", data={"k": "v"}
        )
        cli_id = twins.cli.notify(
            ops.pebble.NoticeType.CUSTOM, "shimmer.test/byid", data={"k": "v"}
        )
        s = twins.socket.get_notice(socket_id)
        c = twins.cli.get_notice(cli_id)
        assert_parity(s, c, drop={"id"})


# get_warnings() has no parity test: ops.pebble.Client hits /v1/warnings which
# modern Pebble no longer serves (warnings are surfaced as notices), so the
# socket client raises APIError(404) while shimmer returns a translated list.
# The CLI-side behaviour is covered by unit tests. ack_warnings() likewise has
# no parity: `pebble okay` cannot honour ops's timestamp semantics, so shimmer
# raises NotImplementedError (covered by test_ack_warnings_unsupported).


class TestIdentityParity:
    # Use 'local' (user-id) identities: 'basic' auth stores a salted password
    # hash that differs between daemons, which is not a real divergence.
    IDENTITIES: ClassVar[dict[str, ops.pebble.IdentityDict]] = {
        "alice": {"access": "admin", "local": {"user-id": 1000}}
    }

    def test_get_identities_empty(self, twins: Twins):
        s, c = both_results(twins, lambda cl: cl.get_identities())
        assert_parity(s, c)

    def test_replace_identities(self, twins: Twins):
        for client in twins.both:
            client.replace_identities(self.IDENTITIES)
        s, c = both_results(twins, lambda cl: cl.get_identities())
        assert_parity(s, c)
        assert "alice" in c

    def test_remove_identities(self, twins: Twins):
        for client in twins.both:
            client.replace_identities(self.IDENTITIES)
            client.remove_identities(["alice"])
        s, c = both_results(twins, lambda cl: cl.get_identities())
        assert_parity(s, c)
        assert "alice" not in c


class TestErrorParity:
    def test_start_unknown_service(self, twins: Twins):
        assert_same_exception(twins, lambda cl: cl.start_services(["nonexistent"]))

    def test_pull_missing_file(self, twins: Twins):
        # Both must raise ops.pebble.PathError (not APIError).
        socket_exc, _ = assert_same_exception(twins, lambda cl: cl.pull("/nonexistent/file.txt"))
        assert isinstance(socket_exc, ops.pebble.PathError)

    def test_pull_missing_file_long_path(self, twins: Twins):
        """A path long enough that the CLI word-wraps the error it reports.

        The CLI re-flows error messages to the terminal width, and at this
        length the wrap falls inside ``no such file or directory`` -- the exact
        phrase shimmer recovers the ``PathError`` kind from. Both clients must
        still raise ``PathError``, with the same kind and the same message.
        """
        path = "/nonexistent/" + "a" * 42
        socket_exc, cli_exc = assert_same_exception(twins, lambda cl: cl.pull(path))
        assert isinstance(socket_exc, ops.pebble.PathError)
        assert isinstance(cli_exc, ops.pebble.PathError)
        assert cli_exc.kind == socket_exc.kind
        assert cli_exc.message == socket_exc.message

    @pytest.mark.parametrize(
        "layer",
        [
            pytest.param("services: [", id="bad YAML"),
            pytest.param(
                "services: {a: {override: replace, command: x, bogus: 1}}", id="unknown key"
            ),
            pytest.param("services: {a: {command: x}}", id="no override"),
            pytest.param("services: {a: {override: replace}}", id="no command"),
            pytest.param("services: {a: }", id="null service"),
            pytest.param("services: {pebble: {override: replace, command: x}}", id="reserved"),
            pytest.param(
                "services: {a: {override: replace, command: x, on-failure: y}}",
                id="bad on-failure",
            ),
            pytest.param(
                "services: {a: {override: replace, command: x, requires: [nope]}}",
                id="unknown dependency",
            ),
            pytest.param(
                "services: {a: {override: replace, command: x, after: [b]},"
                " b: {override: replace, command: x, after: [a]}}",
                id="loop",
            ),
            pytest.param(
                "checks: {a: {override: replace, http: {url: 'http://x'}, period: 0s}}",
                id="zero period",
            ),
            pytest.param(
                "log-targets: {a: {override: replace, type: loki, location: x, services: [nope]}}",
                id="unknown log service",
            ),
        ],
    )
    def test_add_invalid_layer(self, twins: Twins, layer: str):
        assert_same_api_error(twins, lambda cl: cl.add_layer("invalid", layer))

    def test_add_layer_bad_label(self, twins: Twins):
        for label in ("", "pebble-reserved", "test"):
            assert_same_api_error(twins, lambda cl, lb=label: cl.add_layer(lb, EXTRA_LAYER))

    def test_add_layer_needs_inner(self, twins: Twins):
        for client in twins.both:
            client.add_layer("sub/a", "")
            client.add_layer("other", "")
        assert_same_api_error(twins, lambda cl: cl.add_layer("sub/b", ""))

    @pytest.mark.parametrize(
        ("path", "pattern"),
        [
            ("missing", None),
            ("file/child", None),
            ("loop", None),
            ("secret", None),
            (".", "["),
            (".", "app["),
            (".", "a\\"),
            (".", "[]a]"),
        ],
    )
    def test_list_files_errors(
        self, twins: Twins, tmp_path: pathlib.Path, path: str, pattern: str | None
    ):
        if path == "secret" and os.geteuid() == 0:
            pytest.skip("root can list any directory")
        (tmp_path / "file").touch()
        (tmp_path / "loop").symlink_to("loop")
        (tmp_path / "secret").mkdir(mode=0)
        assert_same_api_error(
            twins, lambda cl: cl.list_files(str(tmp_path / path), pattern=pattern)
        )

    @pytest.mark.parametrize("path", ["", "relative"])
    def test_list_files_bad_path(self, twins: Twins, path: str):
        assert_same_api_error(twins, lambda cl: cl.list_files(path))

    def test_container_exists_and_isdir(self, twins: Twins):
        for client in twins.both:
            container = ops.Container("c", mock.Mock(), pebble_client=client)
            assert container.exists("/etc")
            assert container.isdir("/etc")
            assert not container.exists("/nonexistent")
            assert not container.isdir("/nonexistent")

    def test_remove_missing_file(self, twins: Twins):
        socket_exc, _ = assert_same_exception(
            twins, lambda cl: cl.remove_path("/nonexistent/file.txt")
        )
        assert isinstance(socket_exc, ops.pebble.PathError)

    def test_get_change_unknown_id(self, twins: Twins):
        assert_same_exception(twins, lambda cl: cl.get_change("999999"))


class TestUnreachableParity:
    """Both clients must report an unreachable daemon the same way."""

    @pytest.fixture(params=["missing", "refused"])
    def twins(self, request, tmp_path: pathlib.Path, pebble_binary: str) -> Twins:
        path = tmp_path / ".pebble.socket"
        if request.param == "refused":
            # A socket file with nothing listening on it.
            with socket.socket(socket.AF_UNIX) as sock:
                sock.bind(str(path))
        return Twins(
            socket=ops.pebble.Client(socket_path=str(path)),
            # The default timeout, which the CLI's own retries outlast.
            cli=PebbleCliClient(socket_path=str(path), pebble_binary=pebble_binary),
        )

    @pytest.mark.parametrize(
        "op",
        [
            lambda cl: cl.get_services(),
            lambda cl: cl.list_files("/"),
            lambda cl: cl.add_layer("a", ""),
            lambda cl: cl.start_services(["a"]),
            lambda cl: cl.make_dir("/tmp/parity_unreachable"),
        ],
    )
    def test_raises_connection_error(self, twins: Twins, op):
        for client in twins.both:
            with pytest.raises(ops.pebble.ConnectionError):
                op(client)

    def test_container_can_connect(self, twins: Twins):
        for client in twins.both:
            container = ops.Container("c", mock.Mock(), pebble_client=client)
            assert container.can_connect() is False

    def test_retry_error_is_connection_error(self, twins: Twins):
        # A timeout long enough for the CLI to give up by itself.
        twins.cli.timeout = 15.0
        assert_same_exception(twins, lambda cl: cl.get_services())
