"""`job-finder gaps`: the skills you are missing most often across every job a search found."""

import argparse
import json
import os
import sys

from job_finder import ui


def _profile_units():
    """Lines of evidence in your current profile (None if no profile can be read)."""
    try:
        from backend.job_finder_mcp.tools.profile_tools import load_profile_data
        from backend.services import cv_tailor
        cand = (load_profile_data() or {}).get("candidate") or {}
        return cv_tailor.evidence_units(cv_tailor.master_cv_from_profile(cand)) if cand else None
    except Exception:
        return None


def _profile_matcher():
    """Built-in synonyms plus the profile's own `synonyms` / `implies`."""
    try:
        from backend.job_finder_mcp.tools.profile_tools import load_profile_data
        from backend.services.synonyms import Matcher
        return Matcher.from_candidate((load_profile_data() or {}).get("candidate") or {})
    except Exception:
        return None


def run(args: argparse.Namespace):
    from backend.services import gap_report, searches
    from backend.services.excel_tracker import ExcelTracker

    try:
        chosen = searches.list_searches() if args.all else [searches.resolve_current(args.search)]
    except KeyError as e:
        ui.error(str(e))
        sys.exit(2)
    chosen = [s for s in chosen if s.exists]
    if not chosen:
        ui.error("No scanned jobs yet. Run `job-finder scan ...` first.")
        sys.exit(1)

    rows = []
    for s in chosen:
        rows += ExcelTracker(s.scanned).rows()
    statuses = None if args.status == "all" else [x.strip() for x in args.status.split(",") if x.strip()]
    report = gap_report.aggregate(rows, evidence_units=_profile_units(), statuses=statuses, matcher=_profile_matcher())
    name = "all searches" if args.all else chosen[0].name

    if args.json:
        print(json.dumps({"search": name, "jobs": report["jobs"], "scored": report["scored"], "scored_by": report["scored_by"],
                          "gaps": [g.as_dict(report["scored"]) for g in report["gaps"][: args.top]],
                          "tools": [g.as_dict(report["scored"]) for g in report["tools"][: args.top]]}, indent=2))
        return

    md = gap_report.render_markdown(report, name, top=args.top)
    out = args.out or os.path.join(searches.tracker_dir() if args.all else chosen[0].folder, "gaps_report.md")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(md)

    total = report["scored"]
    if not total:
        ui.info("No scored jobs in this search yet.")
        return
    prof = {True: "yes", False: "no", None: "-"}
    ui.print_table(f"Most common gaps across {total} job(s) ({name})",
                   ["#", "Gap", "Missing in", "% jobs", "Near miss", "Partial", "In profile now"],
                   [[str(n), g.label[:46], str(g.missing), f"{g.as_dict(total)['pct_of_jobs']}%", str(g.near_miss),
                     str(g.partial), prof[g.in_profile]] for n, g in enumerate(report["gaps"][: args.top], 1)], status_col=None)
    if report["tools"]:
        ui.print_table("Named tools & technologies", ["#", "Tool", "Missing in", "Near miss", "In profile now"],
                       [[str(n), g.label, str(g.missing), str(g.near_miss), prof[g.in_profile]]
                        for n, g in enumerate(report["tools"][: min(args.top, 15)], 1)], status_col=None)
    ui.info(f"Full report: {out}")
