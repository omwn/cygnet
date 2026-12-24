#!/usr/bin/env python3
"""
Step 1: clean every source wordnet listed in wordnets.toml (cygnet_build.clean)
into a .cyg file in bin/cyg, which the merge reads, with its cleaning log in
bin/cygnets_presynth; with --with-lmf, also into a cleaned WN-LMF file
there.  A source that is already a .cyg file is validated and copied to
bin/cyg as it is.  CILI (bin/cili.tsv) is written as bin/cyg/cili.cyg.
"""

import dataclasses
import json
import multiprocessing
import os
import contextlib
import io
import shutil
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from cygnet_build import cili, clean, languages, licences, linker, lmf, multilex, relations
from cygnet_build import wordnets as wordnets_toml
from cygnet_build.clean import (
    CleanOptions,
    CleanResult,
    clean_source,
    source_version,
)
from cygnet_build.format import cyg as cyg_format
from cygnet_build.languages import LanguageCodeError, LanguageLevelError, normalise_language
from cygnet_build.lmf import DIRECTION_SWAP_CONFIG_FILENAME, load_direction_swap_config
from cygnet_build.multilex import (
    SharedConcepts,
    build_concept_map,
    fix_language,
    language_problem,
    match_language,
    read_lexicon_header,
    url_stem,
)
from cygnet_build.presynth import (
    log_path,
    read_manifest,
    read_manifest_converter,
    source_hash,
    write_manifest,
    write_sources,
)
from cygnet_build.wordnets import OLD_MUL_KEY, WordnetSource, load_wordnets

# Language of the concepts lexicon of a multi-lexicon release.
MUL_KEY = "mul"

# The code that determines the outputs. An existing output is reused only if
# the last manifest lists it with the same hash of these files; otherwise it
# is cleaned again, so a cleaner change reaches every wordnet.
CLEANER_SOURCES = (
    clean.__file__,
    cili.__file__,
    lmf.__file__,
    linker.__file__,
    multilex.__file__,
    languages.__file__,
    licences.__file__,
    relations.__file__,
    relations.REGISTRY_FILE,
    cyg_format.__file__,
    cyg_format.SCHEMA_FILE,
    wordnets_toml.__file__,
    __file__,
)

# Sources cleaned at once by default.  Each worker holds its own spaCy or
# UDPipe pipeline (plWordNet's takes over 1 GB), so not one per core.
# Peak memory of one worker: the source's XML tree and the language model of
# its examples (about 0.8 GB for the Estonian wordnet; plWordNet's model alone
# is over 1 GB).
WORKER_MEMORY = 2 * 1024**3


def default_jobs() -> int:
    """How many sources to clean at once: one per CPU, up to 8, and no more
    than fit in half the machine's memory, which leaves the rest for the
    main process and everything else (8 would need 16 GB).

    Returns:
        At least 1.
    """
    try:
        memory = os.sysconf('SC_PHYS_PAGES') * os.sysconf('SC_PAGE_SIZE')
    except (ValueError, OSError, AttributeError):   # no sysconf (Windows)
        memory = 8 * WORKER_MEMORY
    return max(1, min(8, os.cpu_count() or 1, memory // 2 // WORKER_MEMORY))


DEFAULT_JOBS = default_jobs()

# Some hosts (e.g. SADiLaR's DSpace bitstream URLs) put no filename in the
# URL at all — it's just ".../download" — so the extracted content's actual
# name bears no relation to anything url_stem() can derive. Map those URLs
# directly to their real resource stem.
_KNOWN_STEM_OVERRIDES = {
    "https://repo.sadilar.org/bitstreams/519cda34-0ff4-40a4-a02d-2341d9d7499c/download": "wnxho",
    "https://repo.sadilar.org/bitstreams/68f7ac3d-0cad-4249-a548-98001f76165e/download": "wnzul",
    "https://repo.sadilar.org/bitstreams/359a5b50-479b-4ca5-be1a-b2bd645e3add/download": "wnnso",
    "https://repo.sadilar.org/bitstreams/8d8a8cac-53ba-4ca6-a79e-55f6de7e15e0/download": "wntsn",
    "https://repo.sadilar.org/bitstreams/5983a7b5-1a5e-4992-8e6b-a3f2bbc860b2/download": "wnven",
}
# The same, by language key, for a wordnets.toml in the old by-language format.
_KNOWN_STEM_OVERRIDES_BY_KEY = {
    "xh": "wnxho",
    "zu": "wnzul",
    "nso": "wnnso",
    "tn": "wntsn",
    "ve": "wnven",
}


def _xml_sources(toml_path: Path) -> list[WordnetSource]:
    """The wordnets.toml entries that are WN-LMF (not .cyg) sources."""
    return [s for s in load_wordnets(toml_path) if not cyg_format.is_cyg(s.url)]


def collect_xml_files(toml_path: Path, raw_wns_dir: Path) -> list[Path]:
    """Collect XML files from raw_wns_dir matching the URLs in wordnets.toml.

    Handles both flat files (from per-language downloads) and the nested
    omw-2.0/omw-{lang}/omw-{lang}.xml layout from a full OMW bundle.  A .cyg
    source is not among them (see collect_cyg_files()).

    Args:
        toml_path: Path to wordnets.toml.
        raw_wns_dir: Directory containing downloaded wordnet XML files.

    Returns:
        Deduplicated list of matching XML paths, sorted.
    """
    return sorted(sources_by_file(toml_path, raw_wns_dir))


def sources_by_file(toml_path: Path, raw_wns_dir: Path) -> dict[Path, WordnetSource]:
    """The wordnets.toml entry each raw XML file came from.

    Args:
        toml_path: Path to wordnets.toml.
        raw_wns_dir: Directory containing downloaded wordnet XML files.

    Returns:
        {raw XML path: entry}.  Files are matched by the beginning of
        their name, so one can match two URLs (LatinWordNet_revised.xml
        matches LatinWordNet.xml.xz too): it is the longer name's, and the
        first's of two as long.
    """
    found: dict[Path, WordnetSource] = {}
    for source in _xml_sources(Path(toml_path)):
        for m in _match_url(source.url, Path(raw_wns_dir), source.old_key):
            if m not in found or len(url_stem(source.url)) > len(url_stem(found[m].url)):
                found[m] = source
    return found


def source_urls(toml_path: Path, raw_wns_dir: Path) -> dict[Path, str]:
    """The wordnets.toml URL each raw XML file came from.

    Args:
        toml_path: Path to wordnets.toml.
        raw_wns_dir: Directory containing downloaded wordnet XML files.

    Returns:
        {raw XML path: URL} (see sources_by_file()).
    """
    return {path: source.url for path, source in sources_by_file(toml_path, raw_wns_dir).items()}


def collect_cyg_files(toml_path: Path, raw_wns_dir: Path) -> dict[Path, str]:
    """The downloaded .cyg sources wordnets.toml lists.

    Args:
        toml_path: Path to wordnets.toml.
        raw_wns_dir: Directory the sources were downloaded to.

    Returns:
        {.cyg file: its URL}, for those that are present (a missing one is
        reported).
    """
    found: dict[Path, str] = {}
    for source in load_wordnets(toml_path):
        if not cyg_format.is_cyg(source.url):
            continue
        path = Path(raw_wns_dir) / source.url.split("?")[0].rstrip("/").split("/")[-1]
        if path.exists():
            found.setdefault(path, source.url)
        else:
            print(f"  Warning: no .cyg file found for {source.url} ({path.name})")
    return found


def _match_url(url: str, raw_wns_dir: Path, key: str | None = None) -> list[Path]:
    """Find the raw XML files that came from one wordnets.toml URL.

    Args:
        url: Source URL from wordnets.toml
        raw_wns_dir: Directory containing downloaded wordnet XML files
        key: The language key the URL is listed under, in a wordnets.toml
            of the old by-language format

    Returns:
        Matching XML paths (empty, with a warning, if there are none)
    """
    stem = url_stem(url)
    matches = (
        sorted(raw_wns_dir.glob(f"{stem}*.xml"))
        + sorted(raw_wns_dir.glob(f"{stem}*.xml.gz"))
        + sorted(raw_wns_dir.glob(f"{stem}*.xml.xz"))
        + sorted(raw_wns_dir.glob(f"*/{stem}*/*.xml"))
    )
    override = _KNOWN_STEM_OVERRIDES.get(url) or _KNOWN_STEM_OVERRIDES_BY_KEY.get(key or "")
    if not matches and override:
        stem = override
        matches = sorted(raw_wns_dir.glob(f"{stem}*.xml"))
    if not matches:
        print(f"  Warning: no XML found for {url} (stem: {stem})")
    return matches


def drop_unusable_languages(xml_files: list[Path],
                            overrides: dict[Path, str] | None = None) -> list[Path]:
    """Remove lexicons whose language code is missing, invalid or private-use.

    Each removed file is reported in the build log.

    Args:
        xml_files: Collected XML files
        overrides: Language codes wordnets.toml gives for some files

    Returns:
        The files whose (fixed or overridden) language code is usable
    """
    kept = []
    overrides = overrides or {}
    for p in xml_files:
        lang = overrides.get(p) or fix_language(read_lexicon_header(p).language)
        problem = language_problem(lang)
        if problem is None and lang != MUL_KEY:
            try:
                normalise_language(lang)
            except LanguageCodeError:
                problem = "invalid"
        if problem:
            print(f"  Skipping {p.name}: {problem} language code {lang!r}")
        else:
            kept.append(p)
    return kept


def plan_multilexicon(
    toml_path: Path, raw_wns_dir: Path, xml_files: list[Path], all_languages: bool
) -> tuple[dict[Path, CleanOptions], set[Path]]:
    """Decide how to convert each lexicon of the multi-lexicon releases.

    A wordnets.toml URL is a multi-lexicon release when one of its files is
    a concepts lexicon (language="mul"), or, in the old by-language
    format, when it is listed under the 'mul' key.  A release must contain
    exactly one concepts lexicon.  Its member lexicons share its concepts
    by dc:identifier.  A member is kept only if its language already has
    another wordnet in the build, unless all_languages is set; a kept
    member takes the code that wordnet uses (e.g. ar -> arb).

    Args:
        toml_path: Path to wordnets.toml
        raw_wns_dir: Directory containing downloaded wordnet XML files
        xml_files: All XML files collected for the build
        all_languages: Keep members in every language

    Returns:
        (options for each concepts or member file, files to skip)
    """
    mul_urls, groups = [], []
    overrides: dict[Path, str] = {}
    for source in _xml_sources(Path(toml_path)):
        with contextlib.redirect_stdout(io.StringIO()):   # misses are reported elsewhere
            group = _match_url(source.url, Path(raw_wns_dir), source.old_key)
        if source.language:
            overrides.update(dict.fromkeys(group, source.language))
        if source.old_key == OLD_MUL_KEY or any(
                read_lexicon_header(p).language == MUL_KEY for p in group):
            mul_urls.append(source.url)
            groups.append(group)
    if not mul_urls:
        return {}, set()

    mul_files = {p for g in groups for p in g}
    known = {
        overrides.get(p) or fix_language(read_lexicon_header(p).language)
        for p in xml_files
        if p not in mul_files
    } - {None}

    options: dict[Path, CleanOptions] = {}
    skip: set[Path] = set()
    for url, group in zip(mul_urls, groups):
        headers = {p: read_lexicon_header(p) for p in group}
        concept_files = [p for p, h in headers.items() if h.language == MUL_KEY]
        if len(concept_files) != 1:
            print(
                f"  Warning: {url} has {len(concept_files)} 'mul' concepts "
                "lexicons (need exactly 1); skipping the release"
            )
            skip.update(group)
            continue
        concepts = build_concept_map(concept_files[0])
        options[concept_files[0]] = CleanOptions(
            shared=SharedConcepts(concepts, "concepts")
        )
        concepts_header = headers[concept_files[0]]
        requires = (concepts_header.id, concepts_header.version)
        kept, dropped = [], []
        for p, h in sorted(headers.items()):
            if p == concept_files[0]:
                continue
            lang = fix_language(h.language)
            target = match_language(lang, known)
            if target is None and not all_languages:
                skip.add(p)
                dropped.append(lang)
                continue
            options[p] = CleanOptions(
                language=target or lang,
                shared=SharedConcepts(concepts, "member"),
                requires=requires,
            )
            kept.append(lang if target in (None, lang) else f"{lang}->{target}")
        print(
            f"  {concept_files[0].name}: {len(concepts)} concepts, "
            f"{len(kept)} member lexicons kept, {len(dropped)} skipped "
            "(no other wordnet for the language)"
        )
        if kept and not all_languages:
            print(f"    kept: {' '.join(kept)}")
    return options, skip


def _is_concepts_file(options: CleanOptions | None) -> bool:
    return options is not None and options.shared is not None and options.shared.role == "concepts"


def _note_concept_version(output: Path, concept_versions: dict[str, str]) -> None:
    """Record the version a cleaned concepts lexicon carries, for its members
    (if the cleaned file was written)."""
    if not output.exists():
        return
    header = read_lexicon_header(output)
    if header.language == MUL_KEY and header.id and header.version:
        concept_versions[header.id] = header.version


def clean_all(
    cili_file,
    toml_path,
    raw_wns_dir="bin/raw_wns",
    output_dir="bin/cygnets_presynth",
    all_languages=False,
    validate=False,
    jobs=1,
    cyg_dir=None,
    with_lmf=False,
) -> int:
    """Clean every source listed in wordnets.toml into a .cyg file and,
    with *with_lmf*, a WN-LMF file (cygnet_build.clean); write CILI as
    cili.cyg (cygnet_build.cili.write_cili_cyg()).

    An existing output is reused when the manifest says this cleaner made
    it and its .cyg file and log (and WN-LMF file, if wanted) are there;
    otherwise the source is cleaned again.
    The direction-swap config is read from the output directory, where
    Step 0 writes it.  A .cyg source is validated against docs/cygnet.xsd
    and copied to *cyg_dir* unchanged.  Both directories get a manifest.
    Each WN-LMF file is checked against the WN-LMF 1.4 DTD as it is
    written; the ones that are not valid are listed at the end, and do not
    count as errors.

    Args:
        cili_file: The CILI release file (bin/cili.tsv).
        toml_path: Path to wordnets.toml.
        raw_wns_dir: Directory of downloaded source files.
        output_dir: Where the cleaned WN-LMF files, logs and manifest go.
        all_languages: Keep 'mul' members in every language.
        validate: Check each cleaned file with wn (slow for big files).
        jobs: How many sources to clean at once, each in its own process.
            The concepts files of the 'mul' releases are cleaned first, one
            at a time, as their members Require the versions they get.
        cyg_dir: Where the .cyg files and their manifest go (default: cyg/
            beside *output_dir*, so bin/cyg for bin/cygnets_presynth).
        with_lmf: Also write the cleaned WN-LMF files (``build.sh
            --with-lmf``); without it, one left by an earlier build is
            removed.

    Returns:
        The number of sources that failed.

    Raises:
        LanguageLevelError: If the language codes of the .cyg files are not
            all at the same level (cygnet_build.languages).
    """
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    cyg_path = Path(cyg_dir) if cyg_dir is not None else output_path.parent / "cyg"
    cyg_path.mkdir(parents=True, exist_ok=True)
    print(f"Scanning {raw_wns_dir} for XML files (from {toml_path})...")
    by_file = sources_by_file(Path(toml_path), Path(raw_wns_dir))
    xml_files = sorted(by_file)
    cyg_inputs = collect_cyg_files(Path(toml_path), Path(raw_wns_dir))
    if not xml_files and not cyg_inputs:
        print(f"No XML files found matching wordnets.toml entries in {raw_wns_dir}")
        return 0
    overrides = {p: s.language for p, s in by_file.items() if s.language}
    usable = drop_unusable_languages(xml_files, overrides)
    file_options, skip = plan_multilexicon(
        Path(toml_path), Path(raw_wns_dir), usable, all_languages
    )
    # A member of a multi-lexicon release with an unusable code is skipped;
    # any other source with one fails.
    failed = [p for p in xml_files if p not in usable and p not in file_options and p not in skip]
    for p in failed:
        print(f"  Error: cannot clean {p.name}: its language code cannot be made valid")
    xml_files = [p for p in usable if p not in skip]
    # A release's members Require its concepts lexicon at the version the
    # cleaned concepts file carries (CHANGED_SUFFIX if it changed), so the
    # concepts files go first and their members take the version they got.
    xml_files.sort(key=lambda p: not _is_concepts_file(file_options.get(p)))
    concept_versions: dict[str, str] = {}
    print(f"Found {len(xml_files)} files to clean")

    urls = source_urls(Path(toml_path), Path(raw_wns_dir))
    sources: dict[str, dict] = {}
    cleaner_hash = source_hash(CLEANER_SOURCES)
    if read_manifest_converter(output_path) == cleaner_hash:
        reusable = set(read_manifest(output_path) or [])
    else:
        reusable = set()
        print(f"Cleaner {cleaner_hash} has not made these outputs: cleaning all")
    swaps, swap_stats = load_direction_swap_config(output_path / DIRECTION_SWAP_CONFIG_FILENAME)
    if swaps:
        print(f"Direction swaps for {', '.join(sorted(swaps))}")
    print()

    counts = {"cleaned": 0, "unchanged": 0, "reused": 0, "copied": 0, "errors": len(failed)}
    built_by = f"cygnet-clean {cleaner_hash}"
    cyg_planned_at: dict[int, str] = {}   # position in xml_files -> .cyg name
    build_languages: set[str] = set()
    total = len(xml_files)
    planned_at: dict[int, str] = {}   # position in xml_files -> output name
    dtd_checked: dict[str, int] = {}   # WN-LMF output name -> errors the DTD reports
    todo: list[tuple[int, Path, str]] = []   # (position, source, lexicon id)
    for i, xml_file in enumerate(xml_files, 1):
        header = read_lexicon_header(xml_file)
        if header.id is None or header.version is None:
            print(f"[{i}/{total}] {xml_file.name}...")
            print(f"  Skipping {xml_file.name} (could not read the Lexicon header)")
            counts["errors"] += 1
            continue
        version = source_version(header.version)
        output_name = f"{header.id}-{version}.xml"
        cyg_name = f"{header.id}-{version}.cyg"
        url = urls.get(xml_file)
        requires = file_options.get(xml_file, CleanOptions()).requires
        sources[header.id] = {"file": output_name, "url": url,
                              "extras": url_stem(url) if url else None,
                              "requires": requires[0] if requires else None}
        entry = by_file.get(xml_file)
        if entry and entry.publications:
            sources[header.id]["publications"] = list(entry.publications)
        reused_languages = _cyg_languages_of(
            output_path / output_name, entry.gloss_language if entry else None)
        if not with_lmf:
            (output_path / output_name).unlink(missing_ok=True)
        if (output_name in reusable
                and (not with_lmf or (output_path / output_name).exists())
                and (cyg_path / cyg_name).exists() and reused_languages is not None):
            print(f"[{i}/{total}] {xml_file.name}...")
            print(f"  Reusing {output_name} and {cyg_name}")
            _print_gloss_language_origins(log_path(output_path / output_name))
            if with_lmf:
                _note_dtd(output_path / output_name, dtd_checked)
            counts["reused"] += 1
            planned_at[i] = output_name
            cyg_planned_at[i] = cyg_name
            build_languages.update(reused_languages)
            _note_concept_version(output_path / output_name, concept_versions)
            continue
        todo.append((i, xml_file, header.id))

    def options_for(xml_file: Path, lexicon_id: str) -> CleanOptions:
        entry = by_file.get(xml_file)
        base = file_options.get(xml_file) or CleanOptions(language=overrides.get(xml_file))
        options = dataclasses.replace(
            base,
            direction_swaps=swaps.get(lexicon_id, frozenset()),
            swap_stats=swap_stats.get(lexicon_id, {}),
            gloss_language=entry.gloss_language if entry else None,
            truncated_suffixes=entry.truncated_suffixes if entry else (),
            drop_relations=entry.drop_relations if entry else frozenset(),
            built_by=built_by,
        )
        if options.requires and options.requires[0] in concept_versions:
            options = dataclasses.replace(
                options, requires=(options.requires[0], concept_versions[options.requires[0]]))
        return options

    def record(i: int, xml_file: Path,
               outcome: tuple[CleanResult, list[str], list[str]] | Exception) -> None:
        """Print and count what cleaning one source gave."""
        print(f"[{i}/{total}] {xml_file.name}...")
        if isinstance(outcome, Exception):
            print(f"  Error cleaning {xml_file.name}: {outcome}")
            counts["errors"] += 1
            print()
            return
        result, errors, warnings = outcome
        planned_at[i] = result.output.name
        if result.cyg is not None:
            cyg_planned_at[i] = result.cyg.name
            build_languages.update(result.languages)
        _note_concept_version(result.output, concept_versions)
        written = " and ".join(path.name for path in (result.output, result.cyg)
                               if path is not None and path.exists())
        if result.changed:
            changes = json.loads(result.log.read_text(encoding="utf-8"))["changes"]
            summary = ", ".join(f"{k} {v}" for k, v in sorted(changes.items())[:8])
            print(f"  Cleaned to {written} ({summary})")
            counts["cleaned"] += 1
        else:
            print(f"  Unchanged: {written}")
            counts["unchanged"] += 1
        _print_gloss_language_origins(result.log)
        if result.dtd_errors is not None:
            _note_dtd(result.output, dtd_checked)
        for line in warnings:
            print(f"  wn warning {line}")
        for line in errors:
            print(f"  wn ERROR {line}")
        if errors:
            counts["errors"] += 1
        print()

    def clean_here(i: int, xml_file: Path, lexicon_id: str) -> None:
        """Clean one source in this process."""
        try:
            outcome = clean_source(xml_file, Path(cili_file),
                                   options_for(xml_file, lexicon_id), output_path, validate,
                                   cyg_path, with_lmf)
        except Exception as e:  # noqa: BLE001  (one bad source must not stop the batch)
            outcome = e
        record(i, xml_file, outcome)

    if jobs <= 1 or len(todo) <= 1:
        for task in todo:   # concepts files first (xml_files is sorted so)
            clean_here(*task)
    else:
        # The concepts files are cleaned in this process while the workers
        # start on the other sources; only their members wait for them, as
        # a member Requires its concepts lexicon at its cleaned version.
        # Each batch goes largest first: the slowest source sets how long
        # the step takes, so it must not wait for a free worker.
        def largest_first(tasks):
            return sorted(tasks, key=lambda t: -t[1].stat().st_size)

        def role(task) -> str | None:
            options = file_options.get(task[1])
            return options.shared.role if options and options.shared else None

        concepts = [t for t in todo if role(t) == "concepts"]
        members = largest_first(t for t in todo if role(t) == "member")
        others = largest_first(t for t in todo if role(t) is None)
        workers = min(jobs, len(members) + len(others)) or 1
        print(f"Cleaning {len(todo)} files: {len(concepts)} here, "
              f"the rest in {workers} processes\n")
        with ProcessPoolExecutor(max_workers=workers,
                                 mp_context=multiprocessing.get_context("spawn")) as pool:
            def submit(tasks):
                return {pool.submit(clean_source, xml_file, Path(cili_file),
                                    options_for(xml_file, lexicon_id), output_path,
                                    validate, cyg_path, with_lmf): (i, xml_file)
                        for i, xml_file, lexicon_id in tasks}

            futures = submit(others)
            for task in concepts:
                clean_here(*task)
            futures |= submit(members)
            for future in as_completed(futures):
                i, xml_file = futures[future]
                try:
                    outcome = future.result()
                except Exception as e:  # noqa: BLE001  (one bad source must not stop the batch)
                    outcome = e
                record(i, xml_file, outcome)
    planned = [planned_at[i] for i in sorted(planned_at)]
    cyg_planned = [cyg_planned_at[i] for i in sorted(cyg_planned_at)]
    for path, url in sorted(cyg_inputs.items()):
        name = copy_cyg_source(path, cyg_path)
        if name is None:
            counts["errors"] += 1
            continue
        counts["copied"] += 1
        cyg_planned.append(name)
        build_languages.update(cyg_format.languages(cyg_path / name))

    write_manifest(output_path, planned, cleaner_hash)
    write_manifest(cyg_path, cyg_planned, cleaner_hash)
    if Path(cili_file).exists():
        written = cili.write_cili_cyg(Path(cili_file), cyg_path / cili.CILI_CYG_NAME)
        print(f"CILI: {written['concepts']:,} concepts, {written['glosses']:,} glosses "
              f"-> {cyg_path / cili.CILI_CYG_NAME}")
    else:
        print(f"Warning: {cili_file} not found: no {cili.CILI_CYG_NAME}")

    write_sources(output_path, {k: v for k, v in sources.items() if v['file'] in planned})
    print("=" * 70)
    print("Cleaning complete!")
    for key, n in counts.items():
        print(f"  {key.capitalize():10} {n}")
    print(f"  Total:     {len(xml_files) + len(cyg_inputs)}")
    if dtd_checked:
        invalid = {name: n for name, n in sorted(dtd_checked.items()) if n}
        print(f"  DTD:       {len(dtd_checked) - len(invalid)} of {len(dtd_checked)} WN-LMF files valid"
              + (": not valid " + ", ".join(f"{name} ({n})" for name, n in invalid.items())
                 if invalid else ""))
    print(f"  Output:    {cyg_path} (.cyg), {output_dir} (logs"
          f"{', WN-LMF' if with_lmf else ''})")
    print("=" * 70)
    languages.assert_language_levels(build_languages)
    return counts["errors"]


def gloss_language_origins(log: dict) -> str | None:
    """One line saying where the language of a source's glosses came from,
    per language: the source's own labels, or wordnets.toml's
    gloss_language (or, for the old format, the lexicon's); None if the
    cleaning log does not say."""
    origins = (log.get("cyg") or {}).get("gloss_language_from")
    if not origins:
        return None
    names = {"labelled": "from the source's labels",
             "gloss_language": "from gloss_language",
             "lexicon": "from the lexicon"}
    parts = []
    for origin, name in names.items():
        counts = origins.get(origin) or {}
        if counts:
            listed = ", ".join(f"{lang} {n:,}" for lang, n in sorted(counts.items()))
            parts.append(f"{name} {listed}")
    return "; ".join(parts) if parts else "no glosses"


def _print_gloss_language_origins(log_file: Path) -> None:
    """Print gloss_language_origins() of a cleaning log, if it says."""
    try:
        line = gloss_language_origins(json.loads(log_file.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return
    if line:
        print(f"  Gloss languages: {line}")


def _note_dtd(lmf_output: Path, checked: dict[str, int]) -> None:
    """Note in *checked* how many errors the WN-LMF 1.4 DTD reports for a
    cleaned WN-LMF file, from its cleaning log (``dtd``, which the cleaner
    writes when it writes the file), and print the first if there is one.
    A file that is not valid is reported, not counted as an error of the
    build: what the cleaner leaves is a fault of the source."""
    try:
        dtd = json.loads(log_path(lmf_output).read_text(encoding="utf-8")).get("dtd")
    except (OSError, ValueError):
        return
    if not dtd:
        return
    checked[lmf_output.name] = dtd["errors"]
    if dtd["errors"]:
        print(f"  DTD: not valid, {dtd['errors']} error(s); the first: {dtd['first'][0]}")


def _cyg_languages_of(lmf_output: Path, gloss_language: str | None) -> list[str] | None:
    """The language codes the .cyg file made with a cleaned WN-LMF file
    carries, from its cleaning log; None if the log does not say, or if it
    was cleaned with another gloss_language (so it must be cleaned again)."""
    log = log_path(lmf_output)
    if not log.exists():
        return None
    try:
        data = json.loads(log.read_text(encoding="utf-8"))
        if data.get("gloss_language") != gloss_language:
            return None
        return data["cyg"]["languages"]
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def copy_cyg_source(path: Path, cyg_dir: Path) -> str | None:
    """Validate a .cyg source and copy it, unchanged, into the .cyg directory.

    Args:
        path: The downloaded .cyg (.cyg.gz, .cyg.xz) file.
        cyg_dir: The .cyg output directory.

    Returns:
        The name it was copied under, or None (reported) if it is not valid.
    """
    print(f"{path.name} (.cyg source)...")
    errors = cyg_format.validate(path)
    if errors:
        print(f"  Error: {path.name} is not a valid .cyg file:")
        for line in errors[:10]:
            print(f"    {line}")
        print()
        return None
    target = cyg_dir / path.name
    if path.resolve() != target.resolve():
        shutil.copyfile(path, target)
    print(f"  Valid: copied to {target}\n")
    return path.name


def main():
    import argparse

    sys.stdout.reconfigure(line_buffering=True)

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-wns-dir", default="bin/raw_wns")
    parser.add_argument("--output-dir", default="bin/cygnets_presynth")
    parser.add_argument("--cyg-dir", default=None,
                        help="where the .cyg files go (default: cyg/ beside --output-dir, "
                             "i.e. bin/cyg)")
    parser.add_argument("--cili-file", default="bin/cili.tsv")
    parser.add_argument("--wordnets", default="wordnets.toml")
    parser.add_argument(
        "--validate",
        action="store_true",
        help="check each cleaned file with wn (slow for big files)",
    )
    parser.add_argument(
        "--all-languages",
        action="store_true",
        help="keep the member lexicons of multi-lexicon releases in every "
             "language (for local builds)",
    )
    parser.add_argument(
        "--with-lmf",
        action="store_true",
        help="also write each source's cleaned WN-LMF file (not part of a release)",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=DEFAULT_JOBS,
        help="sources to clean at once, each in its own process "
             f"(default {DEFAULT_JOBS}; 1 for no worker processes)",
    )
    args = parser.parse_args()
    try:
        errors = clean_all(
            cili_file=args.cili_file,
            toml_path=args.wordnets,
            raw_wns_dir=args.raw_wns_dir,
            output_dir=args.output_dir,
            all_languages=args.all_languages,
            validate=args.validate,
            jobs=args.jobs,
            cyg_dir=args.cyg_dir,
            with_lmf=args.with_lmf,
        )
    except LanguageLevelError as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        sys.exit(2)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
