"""
Command-line interface for the MeSH pipeline (invoked via ``main.py mesh``).

  build       parse descYYYY.xml(.gz) [+ suppYYYY.xml(.gz)] → data/terminology/mesh_index_YYYY.json.gz
  info        print index metadata
  match       match one or more condition strings
  match-file  match a CSV column and write results to CSV
  validate    measure precision per tier against expected MeSH UIs
  abbreviations  check the curated abbreviation table against the index
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from pathlib import Path

from ...models.enums import DESCRIPTOR_TIERS, MeshMatchTier
from .abbreviations import DEFAULT_TABLE, build_table, read_rows
from .matcher import MeshMatch, MeshMatcher
from .mesh_index import MeshIndex, MeshIndexError
from .mesh_loader import (  # noqa: I001
    SCR_CLASS_CHEMICAL,
    SCR_CLASS_DISEASE,
    SCR_CLASS_ORGANISM,
    SCR_CLASS_PROTOCOL,
    MeshLoadError,
    detect_mesh_version,
    file_sha256,
    iter_descriptors,
    iter_supplementals,
)
from .text import normalize
from .therapeutic_area import parse_branches

_MESH_UI = re.compile(r"^[DC]\d{6,9}$")

def _index_dir() -> Path:
    from ...config import load_settings

    return load_settings().mesh_index_dir


def _source_dir() -> Path:
    from ...config import load_settings

    return load_settings().mesh_source_dir


def discover_mesh_files(source_dir: Path) -> tuple[Path | None, Path | None]:
    """Newest descYYYY.xml(.gz) in ``source_dir`` and the suppYYYY file of the same year, if present."""
    def year_of(path: Path) -> str:
        return detect_mesh_version(path) or ""

    descriptors = sorted((p for pattern in ("desc*.xml", "desc*.xml.gz", "desc*.gz")
                          for p in source_dir.glob(pattern)), key=year_of)
    if not descriptors:
        return None, None
    desc = descriptors[-1]
    year = year_of(desc)
    supp = next((p for pattern in (f"supp{year}.xml", f"supp{year}.xml.gz", f"supp{year}.gz")
                 for p in source_dir.glob(pattern)), None)
    return desc, supp
EXIT_OK, EXIT_ERROR = 0, 2


# ── helpers ────────────────────────────────────────────────────────────────
_SCR_CLASS_NAMES = {
    "disease": SCR_CLASS_DISEASE,
    "chemical": SCR_CLASS_CHEMICAL,
    "protocol": SCR_CLASS_PROTOCOL,
    "organism": SCR_CLASS_ORGANISM,
}


def _progress(items: Iterator, every: int = 5000, label: str = "descriptors") -> Iterator:
    count = 0
    for item in items:
        count += 1
        if count % every == 0:
            print(f"  … {count:,} {label} parsed", file=sys.stderr)
        yield item


def _resolve_index_path(arg: str | None) -> Path:
    if arg:
        return Path(arg)
    index_dir = _index_dir()
    candidates = sorted(index_dir.glob("mesh_index_*.json.gz"))
    if not candidates:
        raise MeshIndexError(f"no index found in {index_dir}/ — run 'mesh build' first or pass --index")
    return candidates[-1]  # latest year sorts last


def _branches_from(values: Sequence[str] | None) -> list[str]:
    """Accept bare prefixes ("C04") or CTIS strings ("Diseases [C] - Neoplasms [C04]")."""
    out: set[str] = set()
    for v in values or ():
        parsed = parse_branches([v])
        out.update(parsed or ([v.strip().upper()] if v.strip() else []))
    return sorted(out)


def _match_row(m: MeshMatch) -> dict[str, str]:
    return {
        "tier": m.tier.value,
        "mesh_ui": m.mesh_ui or "",
        "mesh_label": m.mesh_label or "",
        "tree_numbers": ";".join(m.tree_numbers),
        "matched_key": m.matched_key or "",
        "candidates": ";".join(m.candidates),
        "ambiguous": "yes" if m.is_ambiguous else "",
        "outside_branch": "yes" if m.outside_branch else "",
    }


def _load_matcher(index_arg: str | None) -> tuple[MeshIndex, MeshMatcher]:
    started = time.perf_counter()
    index = MeshIndex.load(_resolve_index_path(index_arg))
    supplementary = sum(1 for info in index.descriptors.values() if info.supplemental)
    print(
        f"Loaded MeSH {index.mesh_version} index ({len(index.descriptors) - supplementary:,} descriptors, "
        f"{supplementary:,} supplementary concepts) in {time.perf_counter() - started:.1f}s",
        file=sys.stderr,
    )
    return index, MeshMatcher(index)


# ── commands ───────────────────────────────────────────────────────────────
def cmd_build(args: argparse.Namespace) -> int:
    found_desc, found_supp = discover_mesh_files(_source_dir())
    xml_path = Path(args.xml) if args.xml else found_desc
    if xml_path is None:
        print(f"No descYYYY.xml(.gz) in {_source_dir()} — download it from NLM there, or pass --xml PATH",
              file=sys.stderr)
        return EXIT_ERROR
    version = args.mesh_version or detect_mesh_version(xml_path)
    if not version:
        print("Cannot infer MeSH year from file name; pass --mesh-version YYYY", file=sys.stderr)
        return EXIT_ERROR
    out = Path(args.out) if args.out else _index_dir() / f"mesh_index_{version}.json.gz"

    supp_path = Path(args.supp) if args.supp else None
    if supp_path is None and not args.xml and not args.no_supp:
        supp_path = found_supp  # auto-discovered alongside the descriptor file
    print(f"Descriptors : {xml_path}" + (f"\nSupplementary: {supp_path}" if supp_path else ""), file=sys.stderr)
    if supp_path is not None and (detect_mesh_version(supp_path) or version) != version:
        print(f"MeSH year mismatch: {xml_path.name} vs {supp_path.name}", file=sys.stderr)
        return EXIT_ERROR

    print(f"Hashing {xml_path.name} …", file=sys.stderr)
    sha = file_sha256(xml_path)
    supplementals, supp_sha = None, None
    if supp_path is not None:
        names = [c.strip().casefold() for c in args.supp_classes.split(",") if c.strip()]
        unknown = [n for n in names if n not in _SCR_CLASS_NAMES]
        if unknown or not names:
            print(f"--supp-classes: unknown class(es) {unknown}; choose from {sorted(_SCR_CLASS_NAMES)}",
                  file=sys.stderr)
            return EXIT_ERROR
        classes = frozenset(_SCR_CLASS_NAMES[n] for n in names)
        supp_sha = file_sha256(supp_path)
        print(f"Including supplementary concepts from {supp_path.name} "
              f"(classes: {args.supp_classes})", file=sys.stderr)
        supplementals = _progress(iter_supplementals(supp_path, classes=classes), label="supplementary concepts")
    print(f"Parsing MeSH {version} descriptors …", file=sys.stderr)
    started = time.perf_counter()
    index = MeshIndex.build(
        _progress(iter_descriptors(xml_path)),
        mesh_version=version,
        source_file=xml_path.name,
        source_sha256=sha,
        supplementals=supplementals,
        supplementary_file=supp_path.name if supp_path else None,
        supplementary_sha256=supp_sha,
    )
    index.save(out)
    elapsed = time.perf_counter() - started
    meta = index.meta
    print(
        f"Built {out} in {elapsed:.1f}s\n"
        f"  descriptors : {meta['descriptor_count']:,}\n"
        f"  supplementary concepts : {meta['supplementary_count']:,} "
        f"({meta['supplementary_without_tree']:,} without a mapped tree)\n"
        f"  entry terms : {meta['entry_term_count']:,}\n"
        f"  name keys   : {meta['name_key_count']:,}\n"
        f"  entry keys  : {meta['entry_key_count']:,}\n"
        f"  source sha256 {sha}"
    )
    return EXIT_OK


def cmd_info(args: argparse.Namespace) -> int:
    index = MeshIndex.load(_resolve_index_path(args.index))
    print(json.dumps(index.meta, indent=2))
    return EXIT_OK


def cmd_match(args: argparse.Namespace) -> int:
    _, matcher = _load_matcher(args.index)
    branches = _branches_from(args.branch)
    for text in args.text:
        result = _match_row(matcher.match(text, branches))
        if args.json:
            print(json.dumps({"text": text, "branches": branches, **result}, ensure_ascii=False))
        else:
            label = f"{result['mesh_ui']} {result['mesh_label']}".strip() or "—"
            extra = f"  (candidates: {result['candidates']})" if result["ambiguous"] else ""
            print(f"{result['tier']:<14} {label:<55} ← {text!r}{extra}")
    return EXIT_OK


def cmd_match_file(args: argparse.Namespace) -> int:
    _, matcher = _load_matcher(args.index)
    in_path, out_path = Path(args.input), Path(args.output)
    tiers: Counter[str] = Counter()
    with in_path.open(newline="", encoding="utf-8") as fin, out_path.open("w", newline="", encoding="utf-8") as fout:
        reader = csv.DictReader(fin)
        if reader.fieldnames is None or args.text_column not in reader.fieldnames:
            print(f"Column {args.text_column!r} not found in {in_path.name}", file=sys.stderr)
            return EXIT_ERROR
        out_fields = [*reader.fieldnames, *_match_row(MeshMatch(tier=MeshMatchTier.UNMAPPED)).keys()]
        writer = csv.DictWriter(fout, fieldnames=out_fields)
        writer.writeheader()
        for row in reader:
            branches = parse_branches([row.get(args.branch_column, "")]) if args.branch_column else []
            result = _match_row(matcher.match(row.get(args.text_column), branches))
            tiers[result["tier"]] += 1
            writer.writerow({**row, **result})
    total = sum(tiers.values())
    print(f"Wrote {total:,} rows to {out_path}")
    for tier, n in tiers.most_common():
        print(f"  {tier:<14} {n:>8,}  {n / total:6.1%}" if total else "")
    return EXIT_OK


def _expected_uis(index: MeshIndex, cell: str | None) -> set[str]:
    """';'-separated MeSH UIs (D010051) or descriptor names (Ovarian Neoplasms)."""
    out: set[str] = set()
    for value in (cell or "").split(";"):
        value = value.strip()
        if not value:
            continue
        if _MESH_UI.match(value):
            out.add(value)
        else:
            out.update(index.name_keys.get(normalize(value), ()))
    return out


def cmd_validate(args: argparse.Namespace) -> int:
    """
    Expected-column holds the reference MeSH UI(s) or descriptor name(s),
    ';'-separated — e.g. the ClinicalTrials.gov-derived descriptors of a trial
    also registered in CTIS, or AACT browse_conditions mesh_term values.
    """
    index, matcher = _load_matcher(args.index)
    stats: dict[str, Counter[str]] = defaultdict(Counter)
    with Path(args.input).open(newline="", encoding="utf-8") as fin:
        reader = csv.DictReader(fin)
        for row in reader:
            expected = _expected_uis(index, row.get(args.expected_column))
            if not expected:
                continue
            branches = parse_branches([row.get(args.branch_column, "")]) if args.branch_column else []
            m = matcher.match(row.get(args.text_column), branches)
            s = stats[m.tier.value]
            s["n"] += 1
            if m.mesh_ui:
                s["best_correct"] += m.mesh_ui in expected
                s["candidate_hit"] += bool(expected & set(m.candidates))
                expected_tops = {
                    t[:3] for u in expected if (info := index.info(u)) for t in info.tree_numbers
                }
                s["branch_agree"] += any(t[:3] in expected_tops for t in m.tree_numbers)

    total = sum(s["n"] for s in stats.values())
    if not total:
        print("No rows with expected MeSH UIs found.", file=sys.stderr)
        return EXIT_ERROR
    report = {}
    header = f"{'tier':<14} {'n':>7} {'share':>7} {'precision':>10} {'cand.hit':>9} {'branch':>8}"
    print(header + "\n" + "-" * len(header))
    for tier in MeshMatchTier:
        s = stats.get(tier.value)
        if not s:
            continue
        n = s["n"]
        row = {
            "n": n,
            "share": n / total,
            "precision": s["best_correct"] / n if tier in DESCRIPTOR_TIERS else None,
            "candidate_hit_rate": s["candidate_hit"] / n,
            "branch_agreement": s["branch_agree"] / n,
        }
        report[tier.value] = row
        prec = f"{row['precision']:.1%}" if row["precision"] is not None else "—"
        print(
            f"{tier.value:<14} {n:>7,} {row['share']:>7.1%} {prec:>10} "
            f"{row['candidate_hit_rate']:>9.1%} {row['branch_agreement']:>8.1%}"
        )
    print(f"\nRows evaluated: {total:,}  ·  MeSH {index.mesh_version}")
    if args.report:
        Path(args.report).write_text(json.dumps({"mesh_version": index.mesh_version, "rows": total,
                                                 "tiers": report}, indent=2))
        print(f"Report written to {args.report}")
    return EXIT_OK


def cmd_abbreviations(args: argparse.Namespace) -> int:
    index = MeshIndex.load(_resolve_index_path(args.index))
    table_path = Path(args.table) if args.table else DEFAULT_TABLE
    table = build_table(index, read_rows(table_path))
    unresolved = {(r.abbreviation, r.mesh_name) for r in table.unresolved}
    for row in table.rows:
        if (row.abbreviation, row.mesh_name) in unresolved:
            print(f"UNRESOLVED  {row.abbreviation:<8} → {row.mesh_name}")
        else:
            uis = ";".join(index.name_keys.get(normalize(row.mesh_name), ()))
            print(f"ok          {row.abbreviation:<8} → {uis:<12} {row.mesh_name}")
    print(f"\n{len(table.rows) - len(table.unresolved)}/{len(table.rows)} rows resolve against MeSH "
          f"{index.mesh_version} ({table_path.name}). Unresolved rows are ignored by the matcher.")
    return EXIT_OK


# ── entry point ────────────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="main.py mesh", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("build", help="parse descriptor XML and save the index")
    p.add_argument("--xml", help="descYYYY.xml(.gz); default: newest in the configured mesh_source_dir")
    p.add_argument("--out", help="output path (default: <mesh_index_dir>/mesh_index_YYYY.json.gz)")
    p.add_argument("--no-supp", action="store_true", help="do not auto-include suppYYYY from the source folder")
    p.add_argument("--mesh-version", help="override the year inferred from the file name")
    p.add_argument("--supp", help="optional suppYYYY.xml(.gz): supplementary concept records (e.g. rare diseases)")
    p.add_argument("--supp-classes", default="disease",
                   help="comma-separated SCR classes to keep: disease, organism, chemical, protocol (default: disease)")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("info", help="show index metadata")
    p.add_argument("--index")
    p.set_defaults(func=cmd_info)

    p = sub.add_parser("match", help="match condition strings")
    p.add_argument("text", nargs="+")
    p.add_argument("--index")
    p.add_argument("--branch", action="append",
                   help='MeSH branch ("C04") or CTIS therapeutic area string; repeatable')
    p.add_argument("--json", action="store_true", help="one JSON object per line")
    p.set_defaults(func=cmd_match)

    p = sub.add_parser("match-file", help="match a CSV column")
    p.add_argument("--input", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--text-column", default="condition")
    p.add_argument("--branch-column", help="column holding CTIS therapeutic-area text (optional)")
    p.add_argument("--index")
    p.set_defaults(func=cmd_match_file)

    p = sub.add_parser("validate", help="precision per tier against expected MeSH UIs")
    p.add_argument("--input", required=True)
    p.add_argument("--text-column", default="condition")
    p.add_argument("--expected-column", default="expected_mesh_ui")
    p.add_argument("--branch-column")
    p.add_argument("--report", help="write the report as JSON")
    p.add_argument("--index")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("abbreviations", help="check the curated abbreviation table against the index")
    p.add_argument("--index")
    p.add_argument("--table", help="alternative CSV (abbreviation,mesh_descriptor_name,note)")
    p.set_defaults(func=cmd_abbreviations)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (MeshLoadError, MeshIndexError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
