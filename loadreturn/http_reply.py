import json


def send(handler, status, content_type, data):
    handler.send_response(status)
    for key, value in (('Content-Type', content_type), ('Content-Length', str(len(data))),
                       ('Connection', 'close'), ('Cache-Control', 'no-store'),
                       ('X-Content-Type-Options', 'nosniff'),
                       ('Content-Security-Policy', "default-src 'self'; object-src 'none'; frame-ancestors 'none'")):
        handler.send_header(key, value)
    handler.end_headers()
    handler.close_connection = True
    try:
        handler.wfile.write(data)
    except (BrokenPipeError, ConnectionResetError, TimeoutError):
        pass


def json_reply(handler, status, value):
    send(handler, status, 'application/json; charset=utf-8',
         json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
