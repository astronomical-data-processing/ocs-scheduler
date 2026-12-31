# 调度系统的命令行入口，按运行环境启动服务或执行维护命令。
import argparse
import json
import logging
import os
from pathlib import Path

import yaml
from pydantic import TypeAdapter

from .aaos.server import Server
from .clock import Clock
from .data.database import Database
from .models import Conditions, Site, TaskResult
from .scheduler import Scheduler


# 解析命令和站点配置，选择模拟器、调度服务或数据库操作。
def main():
    parser = argparse.ArgumentParser(description="AAOS telescope scheduler")
    parser.add_argument("--config", type=Path, default=Path("config/scheduler.yaml"))
    cmd = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "query"):
        cmd.add_parser(name)
    for name in ("load", "conditions", "result"):
        cmd.add_parser(name).add_argument("file", type=Path)
    for mode in ("serve", "simulate"):
        tcp = cmd.add_parser(mode)
        tcp.add_argument("--host", default="127.0.0.1")
        tcp.add_argument("--port", type=int, default=9100)
        tcp.add_argument("--simulation", default="config/simulation.yaml")
        tcp.add_argument("--state", type=Path, default=Path("/state"))
    args = parser.parse_args()
    site = Site.model_validate(yaml.safe_load(args.config.read_text()))
    if args.command in ("serve", "simulate"):
        logging.basicConfig(level=logging.INFO)
        args.state.mkdir(parents=True, exist_ok=True)
        if os.getenv("OCS_LAB"):
            if args.command == "simulate":
                from .lab.device import run as simulate

                return simulate(site, args)
            from threading import Thread

            from .lab.dispatch import Live
            from .lab.upstream import produce

            with Server(
                (args.host, args.port), Live(site, os.environ["OCS_DSN"]), os.environ["AAOS_KEY"]
            ) as server:
                Thread(target=produce, args=(os.environ["OCS_DSN"], site), daemon=True).start()
                return server.serve_forever()
        clock = Clock(args.simulation, args.state / "clock.json")
        if args.command == "simulate":
            from .simulator import run

            return run(site, clock, args)
    if not os.getenv("OCS_DSN"):
        parser.error("set OCS_DSN to a dedicated PostgreSQL database")
    db = Database(os.environ["OCS_DSN"], site.tel_id)
    scheduler = Scheduler(site, db)
    match args.command:
        case "init":
            db.initialize()
        case "load":
            requests = [
                scheduler.resolve(r)
                for r in TypeAdapter(list[dict]).validate_json(args.file.read_bytes())
            ]
            print(scheduler.submit(requests))

        case "conditions":
            scheduler.observe_conditions(Conditions.model_validate_json(args.file.read_bytes()))
        case "result":
            scheduler.report_result(TaskResult.model_validate_json(args.file.read_bytes()))
        case "query":
            print(json.dumps(scheduler.query(), ensure_ascii=False, indent=2))
        case "serve":
            scheduler.clock = clock
            with Server((args.host, args.port), scheduler, os.environ["AAOS_KEY"]) as server:
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass


if __name__ == "__main__":
    main()
