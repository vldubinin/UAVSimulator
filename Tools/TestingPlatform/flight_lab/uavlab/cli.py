"""
uavlab run <algo.py> [--config test.yaml] [--start auto|wait] [--mode AutoTrack] [--time-limit S] [--no-analysis]
uavlab analyze <sessions/<id>> [--no-llm] [--model claude-opus-5-5]
uavlab improve <algo.py> -c test.yaml [--max-iterations N] [--max-cost USD] [--allow params,code,autopilot_pid] [--approve]
uavlab improve --resume <improve/<run_id>> [--max-iterations N] [--max-cost USD] [--approve]
uavlab apply <improve/<run_id>>
uavlab series <series.yaml> [--report]
uavlab aircraft
uavlab dataset <dataset.yaml>
uavlab train <train.yaml>
uavlab evaluate <evaluate.yaml>
uavlab pipeline <pipeline.yaml>
uavlab pause [--clear | --status]
"""

from __future__ import annotations

import argparse
import sys


def main(argv=None) -> int:
    from .pause import Paused

    try:
        return _main(argv)
    except Paused as p:
        print(f"[uavlab] призупинено: {p.reason}. Продовжити: uavlab pause --clear і та сама команда", flush=True)
        return p.code


def _main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # кирилиця в консолі Windows

    p = argparse.ArgumentParser(prog="uavlab", description="Стенд віртуальних льотних випробувань UAVSimulator")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="провести тест алгоритму")
    r.add_argument("controller", help="файл алгоритму (.py) з підкласом uavlab.Controller або функцією step(obs)")
    r.add_argument("--config", "-c", help="YAML-конфіг тесту")
    r.add_argument("--start", choices=["auto", "wait"], help="auto — стенд стартує симуляцію; wait — Start у меню Unreal")
    r.add_argument("--mode", help="ESimulatorMode для start: auto (AutoTrack, PlaybackAndAutoTrack)")
    r.add_argument("--time-limit", type=float, help="ліміт тривалості, с (симуляційний час)")
    r.add_argument("--no-analysis", action="store_true", help="не запускати аналіз після тесту")
    r.add_argument("--no-llm", action="store_true", help="аналіз лише метриками, без Claude")
    r.add_argument("--map", action="store_true", help="жива карта: літак, трек, точки маршруту (tkintermapview)")
    r.add_argument("--map-autoclose", action="store_true",
                   help="з --map: закрити карту по завершенні тесту, не чекаючи на користувача")

    a = sub.add_parser("analyze", help="(пере)аналізувати записану сесію без Unreal")
    a.add_argument("session_dir")
    a.add_argument("--config", "-c", help="YAML-конфіг (береться секція analysis)")
    a.add_argument("--no-llm", action="store_true")
    a.add_argument("--model")
    a.add_argument("--language")

    im = sub.add_parser("improve", help="цикл тест → аналіз → правка Claude → повторний тест")
    im.add_argument("controller", nargs="?", help="файл алгоритму (не потрібен з --resume)")
    im.add_argument("--resume", metavar="RUN_DIR",
                    help="продовжити перерваний прогін з останнього завершеного кроку (тека improve/<run_id>)")
    im.add_argument("--config", "-c")
    im.add_argument("--max-iterations", type=int)
    im.add_argument("--max-cost", type=float, help="бюджет, $ (оцінка за токенами)")
    im.add_argument("--method", choices=["llm", "optuna", "hybrid"], help="хто змінює версії (improve.method)")
    im.add_argument("--max-flights", type=int, help="межа прогонів разом із базовим, однакова для всіх методів")
    im.add_argument("--allow", help="що можна змінювати: params,code,autopilot_pid")
    im.add_argument("--approve", action="store_true", help="підтверджувати кожну правку перед тестом")
    im.add_argument("--no-iteration-analysis", action="store_true",
                    help="не робити повний LLM-аналіз кожної версії (дешевше; агент бачить лише метрики)")
    im.add_argument("--map", action="store_true",
                    help="жива карта на кожному тесті циклу (закривається сама після тесту)")

    se = sub.add_parser("series", help="пакетний запуск серії тестів і зведена таблиця")
    se.add_argument("series", help="YAML-опис серії (формат — uavlab/series.py)")
    se.add_argument("--report", action="store_true", help="лише перерахувати таблицю, без запусків")

    sub.add_parser("aircraft", help="перелік літаків, доступних у запущеному Unreal")

    for name, text in (("dataset", "згенерувати датасет детектора в Unreal"), ("train", "навчити детектор YOLO"),
                       ("evaluate", "оцінити всі ваги детектора на незалежному наборі"),
                       ("pipeline", "датасет → навчання → серії польотів однією командою")):
        sub.add_parser(name, help=text).add_argument("config", help="YAML-опис (формат — uavlab/%s.py)" % name)

    ap = sub.add_parser("apply", help="перенести найкращу версію improve в оригінальні файли")
    ap.add_argument("run_dir")

    pa = sub.add_parser("pause", help="призупинити довгі роботи після поточного польоту, епохи чи частини датасету")
    pa.add_argument("--clear", action="store_true", help="зняти паузу")
    pa.add_argument("--status", action="store_true", help="лише показати стан")

    args = p.parse_args(argv)

    if args.cmd == "pause":
        from . import pause

        if args.clear:
            pause.clear()
        elif not args.status:
            pause.set_pause()
        print(pause.status())
        return 0

    if args.cmd == "improve":
        from .config import load_config
        from .improve import resume_improve, run_improve

        ic: dict = {}
        if args.max_iterations is not None:
            ic["max_iterations"] = args.max_iterations
        if args.max_cost is not None:
            ic["max_cost_usd"] = args.max_cost
        if args.method:
            ic["method"] = args.method
        if args.max_flights is not None:
            ic["max_flights"] = args.max_flights
        if args.allow:
            ic["allow"] = [a.strip() for a in args.allow.split(",") if a.strip()]
        if args.approve:
            ic["approve"] = True
        if args.no_iteration_analysis:
            ic["analyze_each_iteration"] = False
        if args.map:
            ic["map"] = True

        if args.resume:
            if args.controller or args.config:
                p.error("з --resume алгоритм і конфіг беруться з теки прогону — не вказуйте їх")
            resume_improve(args.resume, ic)  # прапорці CLI перекривають збережені налаштування improve
            return 0
        if not args.controller:
            p.error("вкажіть файл алгоритму або --resume <тека прогону>")
        cfg = load_config(args.config)
        if cfg.get("start") != "auto":
            cfg["start"] = "auto"  # цикл перезапускає тести сам
        cfg["improve"].update(ic)
        run_improve(args.controller, cfg)
        return 0

    if args.cmd == "series":
        from .series import Series

        series = Series(args.series)
        print(series.report() if args.report else series.run())
        return 0

    if args.cmd == "dataset":
        from .dataset import generate, load_spec

        print(generate(load_spec(args.config))["data_yaml"])
        return 0

    if args.cmd == "train":
        from .train import load_spec, train

        print(train(load_spec(args.config))["weights"])
        return 0

    if args.cmd == "evaluate":
        from .evaluate import evaluate, load_spec

        spec = load_spec(args.config)
        evaluate(spec)
        print(spec["out_dir"])
        return 0

    if args.cmd == "pipeline":
        from .pipeline import Pipeline

        print("\n".join(str(p) for p in Pipeline(args.config).run()))
        return 0

    if args.cmd == "aircraft":
        import zmq
        from .config import DEFAULTS
        from .transport import SessionClient

        ep = DEFAULTS["endpoints"]
        session = SessionClient(zmq.Context.instance(), ep["control"], ep["events"])
        try:
            resp = session.request("LIST_AIRCRAFT")
        finally:
            session.close()
        print("\n".join(resp.get("aircraft") or [f"помилка: {resp.get('error')}"]))
        return 0

    if args.cmd == "apply":
        from .improve import apply_run

        apply_run(args.run_dir)
        return 0

    from .config import load_config

    if args.cmd == "run":
        from .bench import run_test

        overrides: dict = {}
        if args.start:
            overrides["start"] = args.start
        if args.mode:
            overrides["mode"] = args.mode
        if args.time_limit is not None:
            overrides.setdefault("stop", {})["time_limit_s"] = args.time_limit
        if args.no_analysis:
            overrides.setdefault("analysis", {})["enabled"] = False
        if args.map:
            overrides.setdefault("viz", {})["enabled"] = True
        if args.map_autoclose:
            overrides.setdefault("viz", {})["keep_open"] = False
        cfg = load_config(args.config, overrides)
        if args.no_llm and cfg["analysis"].get("enabled", True):
            cfg["analysis"]["enabled"] = False
            session_dir = run_test(args.controller, cfg)
            from .analysis import analyze_session
            analyze_session(session_dir, cfg["analysis"], use_llm=False)
        else:
            run_test(args.controller, cfg)
        return 0

    if args.cmd == "analyze":
        from .analysis import analyze_session

        cfg = load_config(args.config)["analysis"]
        if args.model:
            cfg["model"] = args.model
        if args.language:
            cfg["language"] = args.language
        analyze_session(args.session_dir, cfg, use_llm=not args.no_llm)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
