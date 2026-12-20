import json
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import services, telemetry
from app.node_rpc import node_pb2 as pb


class ServiceTests(unittest.TestCase):
    def test_native_socket_appears_and_disappears_without_a_probe_or_docker(self):
        with patch.object(services, "docker_ports", side_effect=subprocess.TimeoutExpired("docker", 1)):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                sock.listen()
                port = sock.getsockname()[1]
                row = next(s for s in services.inventory().entries if s.port == port)
                self.assertEqual(row.source, "native")
                self.assertTrue(row.loopback)
                self.assertTrue(row.name)
                sock.setblocking(False)
                with self.assertRaises(BlockingIOError):
                    sock.accept()
            self.assertNotIn(port, [s.port for s in services.inventory().entries])

    def test_listen_only_reserved_ports_and_ipv6(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "net").mkdir()
        (root / "net/tcp").write_text("header\n" + "".join(
            f"0: {address}:{port:04X} peer {state} x x x x x 123\n"
            for address, port, state in [("00000000", 22, "0A"), ("3500007F", 53, "0A"),
                                         ("0100007F", 3000, "01"), ("0100000A", 8000, "0A")]))
        (root / "net/tcp6").write_text("header\n0: " + "0"*32 + ":1F91 peer 0A x x x x x 124\n")
        with patch.object(services, "PROC", root):
            self.assertEqual(services.listeners(), {8000: (False, "123"), 8081: (True, "124")})

    def test_compose_mapping_replaces_proxy_and_includes_nat_without_proxy(self):
        container = dict(Names=["/dev-api-1"], Command="private", Status="Up 4 minutes (healthy)",
                         Labels={"com.docker.compose.service": "api", "com.docker.compose.project": "dev",
                                 "secret": "private"},
                         Ports=[dict(PrivatePort=8000, PublicPort=8080, IP="0.0.0.0", Type="tcp"),
                                dict(PrivatePort=8000, PublicPort=8080, IP="::", Type="tcp"),
                                dict(PrivatePort=80, PublicPort=8081, IP="127.0.0.1", Type="tcp"),
                                dict(PrivatePort=80, PublicPort=22, IP="127.0.0.1", Type="tcp"),
                                dict(PrivatePort=53, PublicPort=53, Type="udp"), dict(PrivatePort=5432)])
        with patch.object(services.subprocess, "check_output", return_value=json.dumps([container])), \
                patch.object(services, "listeners", return_value={8080: (True, "12")}):
            result = services.inventory()
        self.assertEqual([(s.name, s.project, s.port, s.container_port, s.health, s.loopback)
                          for s in result.entries], [("api", "dev", 8080, 8000, "healthy", True),
                                                   ("api", "dev", 8081, 80, "healthy", True)])
        self.assertNotIn(b"private", result.SerializeToString())

    def test_hidden_native_services_do_not_count_towards_the_limit(self):
        native = {port: (True, str(port)) for port in range(3000, 3005)}
        names = {"socket:[3001]": "tcp", "socket:[3002]": "dolt",
                 "socket:[3003]": "dolt-api", "socket:[3004]": "tcpserver"}
        with patch.object(services, "listeners", return_value=native), \
                patch.object(services, "docker_ports", return_value={}), \
                patch.object(services, "process_names", return_value=names), \
                patch.object(services, "LIMIT", 2):
            result = services.inventory()
        self.assertEqual([(s.port, s.name) for s in result.entries], [(3003, "dolt-api"), (3004, "tcpserver")])
        self.assertFalse(result.truncated)

    def test_explicit_docker_services_keep_their_names(self):
        docker = {p: pb.TCPService(port=p, source="docker", name=name, loopback=True, container_port=80)
                  for p, name in [(8080, "tcp"), (8081, "dolt")]}
        with patch.object(services, "listeners", return_value={8080: (True, "12")}), \
                patch.object(services, "docker_ports", return_value=docker):
            self.assertEqual(list(services.inventory().entries), list(docker.values()))

    def test_largest_inventory_fits_signed_sample(self):
        rows = {p: pb.TCPService(port=p, source="docker", name="a"*63, project="b"*63,
                                 health="unhealthy", loopback=True, container_port=65535)
                for p in range(65000, 65536)}
        with patch.object(services, "listeners", return_value={}), patch.object(services, "docker_ports", return_value=rows):
            inventory = services.inventory()
        self.assertTrue(inventory.truncated)
        self.assertEqual(len(inventory.entries), 128)
        sample = pb.Sample(id="a"*36, metrics=telemetry.snapshot({k: 1 for k in telemetry.UNITS}), services=inventory)
        self.assertLess(sample.ByteSize(), 32 << 10)
