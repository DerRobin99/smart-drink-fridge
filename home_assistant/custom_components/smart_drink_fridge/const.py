from yarl import URL

DOMAIN = "smart_drink_fridge"

CONF_HOST = "host"
CONF_PORT = "port"

DEFAULT_PORT = 5000


def server_url(host, port, use_https=False):
    return URL.build(scheme="https" if use_https else "http", host=host, port=port)
