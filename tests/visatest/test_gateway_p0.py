import socket
import struct
import threading
import unittest

from gateway_p0 import (
    RPC_CALL,
    RPC_REPLY,
    RPC_SUCCESS,
    VXI11_DEVICE_READ,
    VXI11_DEVICE_WRITE,
    VXI11_DOCMD,
    RpcClient,
    RpcError,
    Vxi11Core,
    XdrReader,
    XdrWriter,
)


class XdrTests(unittest.TestCase):
    def test_round_trips_primitives_and_padded_opaque(self):
        writer = XdrWriter()
        writer.int(-7)
        writer.uint(42)
        writer.boolean(True)
        writer.opaque(b"abc")
        reader = XdrReader(bytes(writer.data))
        self.assertEqual(reader.int(), -7)
        self.assertEqual(reader.uint(), 42)
        self.assertTrue(reader.boolean())
        self.assertEqual(reader.opaque(), b"abc")
        self.assertEqual(reader.remaining(), b"")

    def test_rejects_truncated_opaque(self):
        with self.assertRaises(RpcError):
            XdrReader(struct.pack(">I", 4) + b"x").opaque()

    def test_rejects_noncanonical_boolean(self):
        with self.assertRaises(RpcError):
            XdrReader(struct.pack(">I", 2)).boolean()


class RpcClientTests(unittest.TestCase):
    def test_call_uses_record_marking_and_decodes_accepted_reply(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        host, port = server.getsockname()
        observed = []

        def recv_exact(connection, size):
            chunks = bytearray()
            while len(chunks) < size:
                chunk = connection.recv(size - len(chunks))
                if not chunk:
                    raise RpcError("Test server connection closed before request was complete")
                chunks.extend(chunk)
            return bytes(chunks)

        def serve():
            connection, _ = server.accept()
            with connection:
                marker = struct.unpack(">I", recv_exact(connection, 4))[0]
                request = XdrReader(recv_exact(connection, marker & 0x7FFFFFFF))
                xid = request.uint()
                observed.extend([xid, request.uint(), request.uint(), request.uint(), request.uint(), request.uint()])
                request.uint()
                request.opaque()
                request.uint()
                request.opaque()
                observed.append(request.uint())
                reply = XdrWriter()
                reply.uint(xid)
                reply.uint(RPC_REPLY)
                reply.uint(RPC_SUCCESS)
                reply.uint(0)
                reply.opaque(b"")
                reply.uint(RPC_SUCCESS)
                reply.uint(1234)
                payload = bytes(reply.data)
                connection.sendall(struct.pack(">I", 0x80000000 | len(payload)) + payload)
            server.close()

        worker = threading.Thread(target=serve)
        worker.start()
        with RpcClient.connect(host, port, 1) as client:
            self.assertEqual(client.call(0x0607AF, 1, 10, struct.pack(">I", 9)), struct.pack(">I", 1234))
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(observed[1:6], [RPC_CALL, 2, 0x0607AF, 1, 10])
        self.assertEqual(observed[6], 9)


class Vxi11EncodingTests(unittest.TestCase):
    class FakeRpc:
        def __init__(self, response):
            self.response = response
            self.procedure = None
            self.arguments = None

        def call(self, program, version, procedure, arguments):
            self.procedure = procedure
            self.arguments = arguments
            return self.response

    def test_device_write_encodes_end_and_opaque_payload(self):
        response = XdrWriter()
        response.int(0)
        response.uint(3)
        core = Vxi11Core.__new__(Vxi11Core)
        core.rpc = self.FakeRpc(bytes(response.data))

        self.assertEqual(core.device_write(8, b"a\x00b", end=True), (0, 3))
        request = XdrReader(core.rpc.arguments)
        self.assertEqual(request.int(), 8)
        self.assertEqual(request.uint(), 3000)
        self.assertEqual(request.uint(), 3000)
        self.assertEqual(request.int(), 8)
        self.assertEqual(request.opaque(), b"a\x00b")
        self.assertEqual(core.rpc.procedure, VXI11_DEVICE_WRITE)

    def test_device_read_encodes_term_character_and_decodes_reason(self):
        response = XdrWriter()
        response.int(0)
        response.int(2)
        response.opaque(b"\n")
        core = Vxi11Core.__new__(Vxi11Core)
        core.rpc = self.FakeRpc(bytes(response.data))

        self.assertEqual(core.device_read(9, 20, term_char=10), (0, 2, b"\n"))
        request = XdrReader(core.rpc.arguments)
        self.assertEqual(request.int(), 9)
        self.assertEqual(request.uint(), 20)
        self.assertEqual(request.uint(), 3000)
        self.assertEqual(request.uint(), 3000)
        self.assertEqual(request.int(), 128)
        self.assertEqual(request.int(), 10)
        self.assertEqual(core.rpc.procedure, VXI11_DEVICE_READ)

    def test_docmd_encodes_network_order_and_data_size(self):
        response = XdrWriter()
        response.int(0)
        response.opaque(b"\x00\x01")
        core = Vxi11Core.__new__(Vxi11Core)
        core.rpc = self.FakeRpc(bytes(response.data))

        self.assertEqual(core.docmd(4, 0x020001, b"\x00\x01", 2), (0, b"\x00\x01"))
        request = XdrReader(core.rpc.arguments)
        self.assertEqual(request.int(), 4)
        self.assertEqual(request.int(), 0)
        self.assertEqual(request.uint(), 3000)
        self.assertEqual(request.uint(), 3000)
        self.assertEqual(request.int(), 0x020001)
        self.assertTrue(request.boolean())
        self.assertEqual(request.int(), 2)
        self.assertEqual(request.opaque(), b"\x00\x01")
        self.assertEqual(core.rpc.procedure, VXI11_DOCMD)


if __name__ == "__main__":
    unittest.main()
