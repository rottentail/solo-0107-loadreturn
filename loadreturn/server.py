import argparse
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from . import assets, http_reply, request
from .fault import Rejection
from .intake import Intake
from .journal import Journal
from .operations import OPERATIONS
from .vault import Vault

PREFIX = '/loadreturn/'


class Workstation(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, home, inbox=None):
        self.vault = Vault(home)
        self.vault.journal = Journal(home)
        self.intake = Intake(self.vault, self.vault.journal, inbox_dir=inbox)
        self.slots = threading.BoundedSemaphore(8)
        super().__init__(('127.0.0.1', port), Handler)
        self.intake.start()

    def server_close(self):
        try:
            self.intake.stop()
        finally:
            super().server_close()

    def process_request(self, connection, address):
        if not self.slots.acquire(blocking=False):
            try:
                connection.settimeout(0.5)
                connection.sendall(b'HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
            except OSError:
                pass
            finally:
                self.shutdown_request(connection)
            return
        try:
            connection.settimeout(5)
            super().process_request(connection, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, connection, address):
        try:
            super().process_request_thread(connection, address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    def get_route(self):
        port = self.server.server_port
        if self.headers.get('Host') not in (f'127.0.0.1:{port}', f'localhost:{port}'):
            raise Rejection('host', '请通过本机工位地址访问', status=403)
        if not self.path.startswith(PREFIX):
            raise Rejection('route', '工位没有这个入口', status=404)
        return self.path[len(PREFIX):]

    def do_GET(self):
        try:
            media, data = assets.asset(self.get_route())
            http_reply.send(self, 200, media, data)
        except Rejection as error:
            http_reply.json_reply(self, error.status, error.response())
        except OSError:
            http_reply.json_reply(self, 500, {'error': {'code': 'storage', 'message': '工位资源暂不可读'}})

    def do_POST(self):
        try:
            route = self.get_route()
            name = route.removeprefix('api/')
            if name == route or name not in OPERATIONS:
                raise Rejection('route', '工位没有这个操作', status=404)
            value = OPERATIONS[name](self.server.vault, request.body(self.headers, self.rfile))
            http_reply.json_reply(self, 200, value)
        except Rejection as error:
            http_reply.json_reply(self, error.status, error.response())
        except OSError:
            http_reply.json_reply(self, 500, {'error': {'code': 'storage', 'message': '留证目录暂不可用'}})

    def log_message(self, message, *args):
        # The workstation displays structured responses, with no input bytes in the console.
        return


def main():
    parser = argparse.ArgumentParser(description='载回谱本机工位')
    parser.add_argument('--port', type=int, default=8617)
    parser.add_argument('--home', type=Path, default=Path('.loadreturn'))
    parser.add_argument('--inbox', type=Path, default=None,
                        help='台架落地谱件的接收目录，默认为主目录下的 inbox')
    args = parser.parse_args()
    with Workstation(args.port, args.home, inbox=args.inbox) as server:
        print(f'http://127.0.0.1:{server.server_port}{PREFIX}', flush=True)
        print(f'接收目录：{server.intake.inbox}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
