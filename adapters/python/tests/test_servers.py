"""What a server outside the command takes for the work that names it (docs/WORKFLOW.md § Sharing the host)."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest

from atc_testkit import children, cores, host, locations, servers
from host_setup import SERVER, serving

PORT = 8500
TREE = host.Tree(None, 0)
MIB = 1024 ** 2


class Fake:
    """A host whose processes are ``pid: [parent, born, size]``; a size of ``None`` cannot be read."""

    def __init__(self) -> None:
        self.processes: dict[int, list] = {10: [1, 100, 1000]}
        self.listening = {10}
        self.inside: set[int] = set()
        self.ended: dict[int, int] = {}  # what still tells its creation time, for someone has it open
        self.broken: str | None = None

    def _asked(self, name: str) -> None:
        if self.broken == name:
            raise OSError(name)

    def listeners(self, port: int) -> set[int]:
        self._asked("listeners")
        return set(self.listening) if port == PORT else set()

    def parents(self) -> dict[int, int]:
        self._asked("parents")
        return {pid: parent for pid, (parent, _born, _size) in self.processes.items()}

    def born(self, pid: int) -> int | None:
        return self.processes[pid][1] if pid in self.processes else self.ended.get(pid)

    def sizes(self, pids) -> dict[int, int]:
        self._asked("sizes")
        return {pid: self.processes[pid][2] for pid in pids if self.processes[pid][2] is not None}

    def tree(self, tree: host.Tree) -> set[int]:
        assert tree is TREE
        return self.inside


@pytest.fixture
def fake() -> Fake:
    return Fake()


@pytest.fixture
def server(fake: Fake) -> servers.Server:
    server = servers.Server(PORT, fake)
    server.begin()
    assert server.measured
    return server


@pytest.mark.unit
def test_growth_is_what_it_holds_above_the_least_since_the_start(fake: Fake, server: servers.Server) -> None:
    found = []
    for size in (1000, 5000, 400, 400, 3000, 1000):
        fake.processes[10][2] = size
        found.append(server.growth(TREE))
    assert found == [0, 4000, 0, 0, 2600, 600]


@pytest.mark.unit
def test_begin_forgets_what_was_read_before(fake: Fake, server: servers.Server) -> None:
    fake.processes[10][2] = 5000
    server.begin()
    assert server.growth(TREE) == 0
    fake.processes[10][2] = 6000
    assert server.growth(TREE) == 1000


@pytest.mark.unit
def test_begin_looks_the_port_up_again_although_the_old_server_lives(fake: Fake, server: servers.Server) -> None:
    fake.processes[20] = [1, 200, 700]
    fake.listening = {20}
    server.begin()
    fake.processes |= {10: [1, 100, 9000], 20: [1, 200, 750]}
    assert server.growth(TREE) == 50


@pytest.mark.unit
def test_begin_that_cannot_read_ends_what_was_measured(fake: Fake, server: servers.Server) -> None:
    fake.broken = "sizes"
    server.begin()
    assert not server.measured


@pytest.mark.unit
def test_an_ended_server_that_someone_has_open_is_not_followed(fake: Fake, server: servers.Server) -> None:
    del fake.processes[10]
    fake.ended[10] = 100
    fake.processes[20] = [1, 200, 700]
    fake.listening = {20}
    assert server.growth(TREE) == 700


@pytest.mark.unit
def test_a_port_on_which_nothing_listens_is_refused(fake: Fake) -> None:
    fake.listening = set()
    with pytest.raises(locations.Refusal) as refused:
        servers.Server(PORT, fake).begin()
    assert (refused.value.token, refused.value.code) == ("HOST_SERVER_NOT_FOUND", 1)
    assert refused.value.detail == f"nothing listens on port {PORT} of this host"


@pytest.mark.unit
def test_a_server_that_ends_holds_nothing_and_a_later_one_counts_whole(fake: Fake, server: servers.Server) -> None:
    del fake.processes[10]
    fake.listening = set()
    assert server.growth(TREE) == 0
    fake.processes[20] = [1, 200, 700]
    fake.listening = {20}
    assert server.growth(TREE) == 700
    fake.processes[20][2] = 900
    assert server.growth(TREE) == 900


@pytest.mark.unit
@pytest.mark.parametrize("pid", [10, 20])
def test_a_restart_between_two_samples_is_another_server(fake: Fake, server: servers.Server, pid: int) -> None:
    """The process ID may be the old one's; the creation time is not."""
    del fake.processes[10]
    fake.processes[pid] = [1, 200, 1200]
    fake.listening = {pid}
    assert server.growth(TREE) == 1200


@pytest.mark.unit
def test_a_live_server_is_followed_although_it_stopped_listening(fake: Fake, server: servers.Server) -> None:
    fake.listening = set()
    fake.processes[10][2] = 1500
    assert server.growth(TREE) == 500


@pytest.fixture
def two(fake: Fake) -> servers.Server:
    """Two listeners that hold 1000 and 2000."""
    fake.processes[30] = [1, 90, 2000]
    fake.listening = {10, 30}
    server = servers.Server(PORT, fake)
    server.begin()
    return server


@pytest.mark.unit
def test_a_listener_restarted_beside_another_counts_whole(fake: Fake, two: servers.Server) -> None:
    del fake.processes[10]
    fake.processes[20] = [1, 200, 9000]
    fake.listening = {20, 30}
    assert two.growth(TREE) == 9000


@pytest.mark.unit
def test_what_one_listener_took_stays_counted_when_another_restarts(fake: Fake, two: servers.Server) -> None:
    fake.processes[30][2] = 5000
    assert two.growth(TREE) == 3000
    del fake.processes[10]
    fake.listening = {30}
    assert two.growth(TREE) == 3000
    fake.processes[20] = [1, 200, 9000]
    fake.listening = {20, 30}
    assert two.growth(TREE) == 12000


@pytest.mark.unit
def test_what_one_listener_frees_hides_nothing_another_takes(fake: Fake, two: servers.Server) -> None:
    fake.processes[10][2], fake.processes[30][2] = 0, 3000
    assert two.growth(TREE) == 1000


@pytest.mark.unit
def test_a_listener_beside_one_that_hangs_counts_with_it(fake: Fake, server: servers.Server) -> None:
    fake.processes[10][2] = 1100
    fake.processes[20] = [1, 200, 9000]
    fake.listening = {20}
    assert server.growth(TREE) == 9100


@pytest.mark.unit
def test_a_listener_that_joins_counts_whole_and_from_its_own_least(fake: Fake, server: servers.Server) -> None:
    fake.processes[20] = [1, 200, 9000]
    fake.listening = {10, 20}
    assert server.growth(TREE) == 9000
    fake.processes[20][2] = 9500
    assert server.growth(TREE) == 9500


@pytest.mark.unit
def test_a_listener_that_joins_and_cannot_be_read_leaves_the_sample_out(fake: Fake, server: servers.Server) -> None:
    fake.processes[20] = [1, None, 9000]
    fake.listening = {10, 20}
    assert server.growth(TREE) is None
    fake.listening = {10}
    assert server.growth(TREE) == 0


@pytest.mark.unit
def test_a_listener_below_another_is_counted_once(fake: Fake) -> None:
    fake.processes |= {11: [10, 110, 500], 12: [11, 120, 50]}
    fake.listening = {10, 11}
    server = servers.Server(PORT, fake)
    server.begin()
    fake.processes |= {10: [1, 100, 0], 11: [10, 110, 600], 12: [11, 120, 70]}
    assert server.growth(TREE) == 120


@pytest.mark.unit
def test_every_listener_and_every_descendant_counts(fake: Fake) -> None:
    fake.processes |= {11: [10, 110, 10], 12: [11, 120, 20], 30: [1, 90, 300], 40: [1, 100, 7777]}
    fake.listening = {10, 30}
    server = servers.Server(PORT, fake)
    server.begin()
    fake.processes |= {12: [11, 120, 25], 13: [10, 130, 100], 30: [1, 90, 1300], 40: [1, 100, 99999]}
    assert server.growth(TREE) == 5 + 100 + 1000


@pytest.mark.unit
def test_a_process_older_than_its_parent_is_no_descendant(fake: Fake, server: servers.Server) -> None:
    """Its parent ended, and the server got the parent's ID."""
    fake.processes |= {11: [10, 99, 5000], 12: [10, 100, 30]}
    assert server.growth(TREE) == 30


@pytest.mark.unit
def test_parents_that_name_each_other_end_the_walk(fake: Fake, server: servers.Server) -> None:
    fake.processes[10][0] = 11
    fake.processes[11] = [10, 100, 30]
    assert server.growth(TREE) == 30


@pytest.mark.unit
def test_a_server_the_command_restarted_counts_with_its_tree(fake: Fake, server: servers.Server) -> None:
    del fake.processes[10]
    fake.processes |= {20: [5, 200, 4000], 21: [20, 210, 300]}
    fake.listening, fake.inside = {20}, {20, 21}
    assert server.growth(TREE) == 0


@pytest.mark.unit
@pytest.mark.parametrize("broken", ["listeners", "parents", "sizes"])
def test_what_cannot_be_read_at_the_start_is_not_measured_later(fake: Fake, broken: str) -> None:
    server = servers.Server(PORT, fake)
    fake.broken = broken
    server.begin()
    fake.broken = None
    assert not server.measured and server.growth(TREE) is None


@pytest.mark.unit
def test_a_listener_that_cannot_be_opened_is_not_measured(fake: Fake) -> None:
    server = servers.Server(PORT, fake)
    fake.processes[10][1] = None
    server.begin()
    assert not server.measured
    fake.processes[10] = [1, 100, None]
    server.begin()
    assert not server.measured


@pytest.mark.unit
def test_a_sample_that_cannot_be_read_is_none_and_the_next_one_counts(fake: Fake, server: servers.Server) -> None:
    fake.processes[10][2] = 1500
    fake.broken = "sizes"
    assert server.growth(TREE) is None
    fake.broken, fake.processes[10][2] = None, None
    assert server.growth(TREE) is None
    fake.processes[10][2] = 1500
    assert server.growth(TREE) == 500


@pytest.mark.unit
def test_a_descendant_that_cannot_be_read_is_left_out(fake: Fake, server: servers.Server) -> None:
    fake.processes |= {11: [10, 110, None], 12: [10, None, 50]}
    assert server.growth(TREE) == 0


# The readers of the systems

def proc_of(tmp_path: Path) -> servers.Proc:
    """A copy of what ``/proc`` holds, whose ``fd`` links are files with the link's text."""
    def table(name: str, *rows: str) -> None:
        (tmp_path / "net").mkdir(exist_ok=True)
        (tmp_path / "net" / name).write_text("\n".join(["  sl  local_address rem_address st", *rows]) + "\n",
                                             encoding="ascii")

    def process(pid: int, parent: int, group: int, born: int, pages: int, state: str = "S", *fds: str) -> None:
        (tmp_path / str(pid) / "fd").mkdir(parents=True)
        fields = [state, str(parent), str(group), *["0"] * 16, str(born), "0", str(pages), "0"]
        (tmp_path / str(pid) / "stat").write_text(f"{pid} (a b) c) {' '.join(fields)}", encoding="utf-8")
        for number, text in enumerate(fds):
            (tmp_path / str(pid) / "fd" / str(number)).write_text(text, encoding="utf-8")

    def row(address: str, state: str, inode: int) -> str:
        return f"   0: {address} 00000000:0000 {state} 00000000:00000000 00:00000000 00000000  1000        0 {inode} 1"
    table("tcp", row("0100007F:2134", "0A", 501), row("0100007F:2134", "01", 502), row("0100007F:2135", "0A", 503))
    table("tcp6", row("0" * 32 + ":2134", "0A", 504))
    process(10, 1, 10, 100, 3, "S", "/dev/null", "socket:[501]")
    process(11, 10, 10, 110, 4, "S", "socket:[502]", "socket:[503]")
    process(12, 1, 12, 120, 5, "S", "socket:[504]")
    process(13, 10, 10, 130, 0, "Z")
    (tmp_path / "14").mkdir()  # it ended
    (tmp_path / "self").mkdir()  # the reader once more
    (tmp_path / "self" / "stat").write_text((tmp_path / "10" / "stat").read_text(encoding="utf-8"), encoding="utf-8")

    def link(path: Path) -> str:
        text = path.read_text(encoding="utf-8")
        if text == "/dev/null":
            raise OSError("closed")
        return text
    return servers.Proc(tmp_path, 4096, link)


@pytest.mark.unit
def test_proc_gives_the_listeners_and_the_processes(tmp_path: Path) -> None:
    system = proc_of(tmp_path)
    assert system.listeners(0x2134) == {10, 12}
    assert system.listeners(0x2135) == {11} and system.listeners(1) == set()
    assert system.parents() == {10: 1, 11: 10, 12: 1}
    assert [system.born(pid) for pid in (10, 11, 13)] == [100, 110, None]
    assert system.sizes([10, 11, 99]) == {10: 3 * 4096, 11: 4 * 4096}
    assert system.tree(host.Tree(None, 10)) == {10, 11}


@pytest.mark.unit
def test_proc_forgets_a_process_that_ended(tmp_path: Path) -> None:
    system = proc_of(tmp_path)
    system.parents()
    (tmp_path / "10" / "stat").unlink()
    assert system.parents() == {11: 10, 12: 1}
    assert system.born(10) is None and system.sizes([10]) == {} and system.tree(host.Tree(None, 10)) == {11}


@pytest.mark.unit
def test_proc_without_ipv6_reads_ipv4(tmp_path: Path) -> None:
    system = proc_of(tmp_path)
    (tmp_path / "net" / "tcp6").unlink()  # the socket 504 stays a file of the process 12
    assert system.listeners(0x2134) == {10}


@pytest.mark.unit
def test_a_listener_of_another_user_is_no_empty_port(tmp_path: Path) -> None:
    system = proc_of(tmp_path)
    (tmp_path / "11" / "fd" / "1").unlink()
    (tmp_path / "12" / "fd" / "0").unlink()
    for port in (0x2135, 0x2134):  # nobody readable, and one of two
        with pytest.raises(PermissionError):
            system.listeners(port)


@pytest.mark.unit
def test_a_system_without_proc_measures_nothing_and_refuses_nothing(tmp_path: Path) -> None:
    server = servers.Server(PORT, servers.Proc(tmp_path / "none"))
    server.begin()
    assert not server.measured


@contextmanager
def tree_of(*argv: str) -> Iterator[tuple[subprocess.Popen, host.Tree]]:
    from atc_testkit import workers
    process = children.start([sys.executable, "-c", *argv], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                             **({} if os.name == "nt" else {"start_new_session": True}))
    job = workers.StageJob(process)
    try:
        yield process, host.Tree(job.handle, process.pid)
    finally:
        job.close()
        process.kill()
        process.wait()
        process.stdin.close()
        process.stdout.close()


LIVE = pytest.mark.skipif(sys.platform not in ("win32", "linux"), reason="the systems whose memory is read")


@LIVE
@pytest.mark.integration
@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
def test_a_live_server_is_found_by_its_port_and_its_growth_is_read(address: str) -> None:
    if ":" in address and not socket.has_ipv6:
        pytest.skip("no IPv6")
    with serving(address) as (port, ask):
        server = servers.Server(port)
        server.begin()
        assert server.measured and server.growth(TREE) < 50 * MIB
        ask("take 200")
        assert 200 * MIB <= server.growth(TREE) < 300 * MIB
        ask("free")
        assert server.growth(TREE) < 100 * MIB


@LIVE
@pytest.mark.integration
def test_a_live_port_without_a_listener_is_refused_although_it_is_bound() -> None:
    with socket.socket() as bound:
        bound.bind(("127.0.0.1", 0))
        with pytest.raises(locations.Refusal):
            servers.Server(bound.getsockname()[1]).begin()


@LIVE
@pytest.mark.integration
def test_a_live_server_inside_the_tree_is_counted_there() -> None:
    with tree_of(SERVER, "127.0.0.1") as (process, tree):
        server = servers.Server(int(process.stdout.readline()))
        server.begin()
        process.stdin.write("take 200\n")
        process.stdin.flush()
        assert process.stdout.readline() == "done\n"
        assert server.growth(tree) == 0 and host.used_memory(tree) > 200 * MIB


@pytest.mark.unit
def test_a_tree_without_a_job_has_no_process_to_leave_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows answers a query without a Job for the Job of the caller."""
    monkeypatch.setattr(cores, "_kernel", lambda: None)
    monkeypatch.setattr(cores, "members", lambda kernel, job: [os.getpid()])
    assert servers.Windows().tree(TREE) == set()
    assert servers.Windows().tree(host.Tree(7, 0)) == {os.getpid()}


@pytest.mark.unit
def test_a_table_that_grows_between_two_calls_is_read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name != "nt":
        pytest.skip("reads the table of Windows")
    calls: list[int] = []
    real: Callable = servers.ctypes.WinDLL("iphlpapi").GetExtendedTcpTable

    class Library:
        @staticmethod
        def GetExtendedTcpTable(buffer, size, *rest) -> int:
            calls.append(1)
            if len(calls) == 2:
                size._obj.value = 8
                return servers.INSUFFICIENT_BUFFER
            return real(buffer, size, *rest) if len(calls) < 99 else 5
    monkeypatch.setattr(servers.ctypes, "WinDLL", lambda name: Library)
    with socket.create_server(("127.0.0.1", 0)) as listening:
        assert servers.Windows().listeners(listening.getsockname()[1]) == {os.getpid()}
    assert len(calls) > 3
    calls.extend([1] * 99)
    with pytest.raises(OSError):
        servers.Windows().listeners(1)
