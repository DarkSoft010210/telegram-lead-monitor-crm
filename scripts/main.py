"""CLI entrypoint for the modular freelance lead-generation pipeline."""

from __future__ import annotations

import argparse
import json
import logging
import random
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

# Ensure sibling imports resolve whether invoked as `python scripts/main.py` or `python -m scripts.main`
_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import httpx

from bot_ui import run_bot_loop, send_bot_menu
from collectors import collect_all_leads
from config import Settings, load_settings, setup_logging
from filter_local import filter_lead_local
from models import ScoredLead
from notifier import send_lead_notification, send_test_notification
from scorer import LeadScorer
from storage import LeadStorage, detect_urgency, ensure_hashes

logger = logging.getLogger("main")

_STOP_EVENT = threading.Event()


def _handle_sigint(signum: int, frame: Any) -> None:
    del signum, frame
    _STOP_EVENT.set()
    logger.info("Shutdown signal received; stopping cleanly after current step...")


def run_pass(
    settings: Settings,
    *,
    dry_run: bool = False,
    max_llm: int | None = None,
) -> dict[str, Any]:
    """Execute one full Collect -> Dedup -> Stage1 Filter -> Stage2 LLM Score -> Notify pass."""
    llm_cap = settings.max_llm_calls_per_run if max_llm is None else max(0, max_llm)
    storage = LeadStorage(settings.db_path)
    scorer = LeadScorer(settings)

    summary: dict[str, Any] = {
        "dry_run": dry_run,
        "llm_provider": settings.llm_provider,
        "llm_model": scorer.active_model,
        "max_llm": llm_cap,
        "score_threshold": settings.lead_score_threshold,
        "collected_raw": 0,
        "collector_counts": {},
        "duplicates_skipped": 0,
        "new_unique": 0,
        "stage1_dropped": 0,
        "stage1_passed": 0,
        "llm_scored": 0,
        "llm_errors": 0,
        "capped_skipped": 0,
        "qualified_high_score": 0,
        "notified": 0,
        "scored_leads": [],
    }

    try:
        raw_leads, collector_counts = collect_all_leads(settings)
        summary["collected_raw"] = len(raw_leads)
        summary["collector_counts"] = collector_counts

        # In-batch + SQLite dual SHA-256 deduplication and Stage-1 local filter
        candidates: list[tuple[int, Any]] = []
        excluded = settings.excluded_platforms

        for lead in raw_leads:
            ensure_hashes(lead)
            if storage.exists(lead.url_hash, lead.text_fingerprint):
                summary["duplicates_skipped"] += 1
                continue

            summary["new_unique"] += 1
            f_res = filter_lead_local(lead, excluded_platforms=excluded)
            if not f_res.passed:
                storage.insert_lead(lead, status="filtered_local", filter_reason=f_res.reason)
                summary["stage1_dropped"] += 1
                continue

            lead_id = storage.insert_lead(lead, status="new", filter_reason="ok")
            if lead_id is None:
                summary["duplicates_skipped"] += 1
                summary["new_unique"] -= 1
                continue

            summary["stage1_passed"] += 1
            candidates.append((lead_id, lead))

        logger.info(
            "Pass intake: raw=%d | new=%d | dup=%d | stage1_dropped=%d | stage1_passed=%d",
            summary["collected_raw"],
            summary["new_unique"],
            summary["duplicates_skipped"],
            summary["stage1_dropped"],
            summary["stage1_passed"],
        )

        # If current pass found fewer new candidates than llm_cap, drain queued 'new' backlog
        if len(candidates) < llm_cap:
            seen_ids = {lid for lid, _ in candidates}
            backlog = storage.get_pending_leads(llm_cap - len(candidates), exclude_ids=seen_ids)
            if backlog:
                logger.info("Loaded %d queued 'new' leads from backlog", len(backlog))
                candidates.extend(backlog)

        # Stage-2 LLM evaluation (capped by llm_cap)
        scored_results: list[ScoredLead] = []
        if candidates and llm_cap > 0:
            if not scorer.has_api_key():
                logger.warning(
                    "No API key configured for %s; skipping Stage-2 LLM scoring",
                    settings.llm_provider,
                )
            else:
                with httpx.Client(timeout=httpx.Timeout(45.0)) as llm_http:
                    for idx, (lead_id, lead) in enumerate(candidates):
                        if summary["llm_scored"] + summary["llm_errors"] >= llm_cap:
                            # Keep remaining leads as status='new' so subsequent passes can score them
                            summary["capped_skipped"] += 1
                            continue

                        if idx > 0:
                            time.sleep(0.5)

                        try:
                            scored = scorer.score_lead(lead, client=llm_http)
                            storage.update_scored(lead_id, scored)
                            summary["llm_scored"] += 1
                            scored_results.append(scored)

                            if scored.score >= settings.lead_score_threshold:
                                summary["qualified_high_score"] += 1
                                if not dry_run:
                                    try:
                                        urgency = detect_urgency(lead.combined_text)
                                        send_lead_notification(
                                            settings,
                                            scored,
                                            lead_id=lead_id,
                                            urgency=urgency,
                                        )
                                        storage.mark_notified(lead_id)
                                        summary["notified"] += 1
                                    except Exception as exc:
                                        logger.error("Notify error for lead %d: %s", lead_id, exc)
                        except Exception as exc:
                            summary["llm_errors"] += 1
                            storage.update_status(lead_id, "llm_error", str(exc)[:200])
                            logger.warning("LLM scoring error on %s: %s", lead.source_id, exc)
        elif len(candidates) > llm_cap:
            summary["capped_skipped"] = len(candidates)

        summary["scored_leads"] = [
            {
                "source_id": s.raw.source_id,
                "url": s.raw.url,
                "title": s.raw.title[:100],
                "score": s.score,
                "category": s.category,
                "benchmark_category": s.benchmark_category,
                "client_budget": s.client_budget,
                "our_baseline": s.our_baseline,
                "quoted_price": s.quoted_price,
                "reason": s.reason,
                "pitch_draft": s.pitch_draft,
            }
            for s in scored_results
        ]
        summary["db_totals"] = storage.get_summary_counts()
    finally:
        storage.close()

    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Workoverall Modular Freelance Lead-Generation Pipeline"
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single collection, filter, scoring, and notify pass then exit.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Log results and print JSON summary without sending Telegram messages.",
    )
    parser.add_argument(
        "--test-notify",
        action="store_true",
        help="Send 1 formatted test notification to the configured Telegram bot and exit.",
    )
    parser.add_argument(
        "--max-llm",
        type=int,
        default=None,
        help="Cap Stage-2 LLM calls in a single pass (overrides MAX_LLM_CALLS_PER_RUN).",
    )
    parser.add_argument(
        "--bot",
        action="store_true",
        help="Run only the interactive Telegram CRM bot (buttons for browsing & tracking leads).",
    )
    parser.add_argument(
        "--send-menu",
        action="store_true",
        help="Send the interactive CRM menu keyboard + summary stats to Telegram and exit.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    settings = load_settings()
    setup_logging(settings.log_level)

    signal.signal(signal.SIGINT, _handle_sigint)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_sigint)

    if args.test_notify:
        try:
            resp = send_test_notification(settings)
            msg_id = resp.get("result", {}).get("message_id")
            logger.info(
                "Telegram test notification delivered successfully (ok=%s, message_id=%s)",
                resp.get("ok"),
                msg_id,
            )
            print(json.dumps({"ok": bool(resp.get("ok")), "message_id": msg_id}, ensure_ascii=False))
            return 0
        except Exception as exc:
            logger.error("Telegram test notification failed: %s", exc)
            return 1

    if args.send_menu:
        storage = LeadStorage(settings.db_path)
        try:
            resp = send_bot_menu(settings, storage)
            msg_id = resp.get("result", {}).get("message_id")
            print(json.dumps({"ok": bool(resp.get("ok")), "message_id": msg_id}, ensure_ascii=False))
            return 0
        except Exception as exc:
            logger.error("Failed to send bot menu: %s", exc)
            return 1
        finally:
            storage.close()

    if args.bot:
        run_bot_loop(settings, _STOP_EVENT, send_startup_menu=True)
        return 0

    if args.once or args.dry_run:
        summary = run_pass(settings, dry_run=args.dry_run, max_llm=args.max_llm)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    logger.info(
        "Starting continuous daemon + interactive bot (provider=%s, model=%s, threshold=%d, poll=%ds)",
        settings.llm_provider,
        settings.openrouter_model,
        settings.lead_score_threshold,
        settings.poll_interval_seconds,
    )
    bot_thread = threading.Thread(
        target=run_bot_loop,
        args=(settings, _STOP_EVENT),
        kwargs={"send_startup_menu": True},
        daemon=True,
        name="telegram-crm-bot",
    )
    bot_thread.start()

    while not _STOP_EVENT.is_set():
        try:
            summary = run_pass(settings, dry_run=False, max_llm=args.max_llm)
            logger.info(
                "Pass done: raw=%d passed=%d scored=%d high=%d notified=%d",
                summary["collected_raw"],
                summary["stage1_passed"],
                summary["llm_scored"],
                summary["qualified_high_score"],
                summary["notified"],
            )
        except Exception as exc:
            logger.error("Daemon pass failed cleanly: %s", exc)

        wait_total = settings.poll_interval_seconds + random.uniform(5.0, 30.0)
        logger.info("Sleeping %.1fs before next pass...", wait_total)
        _STOP_EVENT.wait(timeout=wait_total)

    bot_thread.join(timeout=5.0)
    logger.info("Daemon stopped cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
