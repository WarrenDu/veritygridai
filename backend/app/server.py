"""Gateway launcher with query-free access logs and opt-in proxy trust."""
import argparse
from copy import deepcopy
from ipaddress import ip_address
from logging import Filter
from os import getenv

import uvicorn
from uvicorn.config import LOGGING_CONFIG


class StripQuery(Filter):
    def filter(self, record):
        # Uvicorn access records contain (peer, method, target, HTTP version, status).
        # Suppress unknown formats rather than logging a potentially sensitive URL.
        if not isinstance(record.args, tuple) or len(record.args) != 5:
            return False
        peer, method, target, version, status = record.args
        if not isinstance(target, str):
            return False
        record.args = (peer, method, target.partition("?")[0], version, status)
        return True


def server_options(trusted_proxies: str = "") -> dict:
    addresses = []
    if trusted_proxies:
        for item in trusted_proxies.split(","):
            address = ip_address(item.strip())
            if address.is_unspecified or address.is_multicast or "%" in item:
                raise ValueError("Expected individual proxy IP addresses")
            addresses.append(str(address))
    config = deepcopy(LOGGING_CONFIG)
    config["filters"] = {"strip_query": {"()": StripQuery}}
    config["loggers"]["uvicorn.access"]["filters"] = ["strip_query"]
    return dict(log_config=config, proxy_headers=bool(addresses), forwarded_allow_ips=addresses)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    try:
        options = server_options(getenv("VERITYGRID_TRUSTED_PROXY_IPS", ""))
    except ValueError:
        parser.error("VERITYGRID_TRUSTED_PROXY_IPS must contain individual proxy IP addresses.")
    uvicorn.run("app.main:app", host=args.host, port=args.port, **options)


if __name__ == "__main__":
    main()
