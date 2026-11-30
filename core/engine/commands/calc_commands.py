"""growth_engine.commands.calc_commands — thin adapter between foundry.py's
CLI dispatch and calc.py's standalone functions.

The math lives in calc.py (zero-deps, runnable standalone). This module
converts the foundry opts dict into the argparse.Namespace calc.py expects
and routes to the right function.
"""

from __future__ import annotations

import json
import sys

import calc
from calc import render_text


def _parse_numbers(opts: dict, *keys: str) -> dict:
    """Pull numeric values out of opts, converting strings as needed."""
    out = {}
    for key in keys:
        raw = opts.get(key)
        if raw is not None:
            try:
                out[key] = float(raw)
            except (TypeError, ValueError):
                raise ValueError(f"--{key.replace('_', '-')} must be a number, got '{raw}'")
    return out


def _run_variant(opts: dict, func, required: list[str], optional: dict[str, object] = None) -> int:
    """Generic runner: build an argparse.Namespace from opts, call calc func."""
    from argparse import Namespace

    # Merge required + optional with defaults
    ns_args = {}
    for key in required:
        val = opts.get(key)
        if val is None:
            # Try CLI-style key (e.g., target_cpa → target-cpa)
            cli_key = key.replace("_", "-")
            val = opts.get(cli_key)
        if val is None:
            print(f"ERROR: --{key.replace('_', '-')} is required for this command.", file=sys.stderr)
            return 2
        try:
            ns_args[key] = float(val) if key not in ("country", "basis", "platform") else str(val)
        except (TypeError, ValueError):
            print(f"ERROR: --{key.replace('_', '-')} must be a number, got '{val}'.", file=sys.stderr)
            return 2

    if optional:
        for key, default in optional.items():
            val = opts.get(key)
            if val is not None and isinstance(default, int) and not isinstance(default, bool):
                num = float(val)   # integer-typed options print as "50", not "50.0"
                ns_args[key] = int(num) if num.is_integer() else num
            elif val is not None and isinstance(default, float):
                ns_args[key] = float(val)
            else:
                ns_args[key] = val if val is not None else default

    # Ensure func is present on namespace
    ns_args["func"] = func
    ns_args["as_json"] = opts.get("as_json", False)
    ns = Namespace(**{k: v for k, v in ns_args.items() if k != "func"})

    try:
        payload = func(ns)
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    if opts.get("as_json"):
        print(json.dumps(payload, indent=2, default=str))
    else:
        print(render_text(payload))
    return 0


def cmd_breakeven(opts: dict) -> int:
    # opts['margin_buffer'] is honoured here; the --margin-buffer CLI flag
    # requires foundry.py parser flag added by slice G.
    return _run_variant(opts, calc.cmd_breakeven, ["price", "cogs"],
                        {"shipping": 0.0, "fees": 0.0, "confirm": 1.0,
                         "deliver": 1.0, "return_cost": 0.0,
                         "margin_buffer": calc.MARGIN_BUFFER})


def cmd_cod(opts: dict) -> int:
    return _run_variant(opts, calc.cmd_cod, ["spend", "orders", "aov", "cogs"],
                        {"confirm": 1.0, "deliver": 1.0, "ship_out": 0.0,
                         "fees": 0.0, "return_cost": 0.0})


def cmd_learning(opts: dict) -> int:
    return _run_variant(opts, cmd_learning_impl, ["cpa"],
                        {"events": 50})


def cmd_learning_impl(ns):
    return calc.cmd_learning(ns)


def cmd_vat(opts: dict) -> int:
    return _run_variant(opts, cmd_vat_impl, ["budget", "country"],
                        {"basis": "inclusive"})


def cmd_vat_impl(ns):
    return calc.cmd_vat(ns)


def cmd_leadgen(opts: dict) -> int:
    return _run_variant(opts, cmd_leadgen_impl, ["deal_value", "close_rate"],
                        {"cogs": 0.0, "qualify_rate": 1.0, "spend": None, "leads": None,
                         "margin_buffer": calc.MARGIN_BUFFER})


def cmd_leadgen_impl(ns):
    if ns.spend is not None:
        ns.spend = float(ns.spend)
    if ns.leads is not None:
        ns.leads = float(ns.leads)
    return calc.cmd_leadgen(ns)