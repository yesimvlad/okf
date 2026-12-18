# Yesim knowledge bundle — OKF 0.3

Product knowledge for Yesim, using [Open Knowledge Format v0.3](https://github.com/open-knowledge-format/open-knowledge-format/blob/main/SPEC.md) and a stricter Yesim publication profile. Start with the [English product reference](markets/en.md) or [bundle index](index.md). [okf.md](https://okf.md/) is an annotated guide; the pinned normative text is in [spec.md](spec.md).

**Current publication status, 2026-12-07:** 58 stable public records require renewed source checks; none currently meets the freshness gate. All 44 locale records and the detailed PL/RO material are preserved. Sixteen locales have historical automated source/language review; 28 remain draft. These are language versions, not a declaration of sales markets, currencies or support languages. See the [0.3 audit and requirement matrix](docs/okf-0.3-upgrade.md).

## Trust and scope

An automated `verified.by` event is not human Product/Legal sign-off or an app/device test. Only verification events at or after `generated.at` count toward the current trust tier. Historical events remain in the record. `stale_after` is a recheck deadline, not a guarantee of accuracy. Dates are never extended merely to pass a build.

The repository also contains drafts and editorial research. `internal/seo/` is a consumer scope label, not access control: this GitHub repository is public. Such research is excluded from consumer exports. Use a private repository if confidentiality is required. Current official terms and the purchased Product Description control product conditions.

## Validate

Python 3.11 or newer:

```bash
python -m pip install -r requirements.txt
python scripts/validate.py --profile okf --report dist/checks/okf.json
python scripts/validate.py --profile yesim --report dist/checks/yesim.json
python -m unittest discover -s tests -v
python scripts/report_readiness.py --report dist/checks/readiness.json
```

The OKF check covers structural conformance and advisory consumer diagnostics. Untyped Markdown, unknown types/keys and missing optional families are allowed. The Yesim profile adds provenance, source IDs, statuses, deadlines and link rules. Neither check proves product accuracy, translation quality, live HTTP availability or external certification.

## Preview while sources await review

```bash
python scripts/export_public.py --preview --out dist/preview-pack
python scripts/export_site.py --preview --out dist/preview-site --base-url https://yesim.app/knowledge/
python scripts/check_site.py dist/preview-site --allow-preview --report dist/checks/preview-site.json
```

Preview includes stale stable records for inspection, keeps their original dates, excludes drafts and marks the result **NOT FOR PUBLICATION**. Every preview HTML page has `noindex, nofollow`; the sitemap is empty. Keep preview on a private/restricted review environment. The Actions artifact is named **yesim-knowledge-preview-NOT-FOR-PUBLICATION-Linux** or **yesim-knowledge-preview-NOT-FOR-PUBLICATION-Windows**; a green technical run is not publication approval.

## Publication candidate after real source review

```bash
python scripts/report_readiness.py --require-ready --report dist/release-readiness.json
python scripts/export_public.py --out dist/public
python scripts/export_site.py --out dist/site-release --base-url https://yesim.app/knowledge/
python scripts/check_site.py dist/site-release --report dist/release-site-check.json
```

Production commands require fresh, stable, public records with current verification and a fresh primary EN reference. Destinations must be absent or empty. They create HTML, clean Markdown, a metadata-preserving OKF copy, indexes, llms.txt, sitemap and manifest; they do not deploy anything. Referenced safe assets are copied; private/draft indexes are regenerated from selected records. `concept_id` is the bundle-relative path without `.md`; legacy Yesim `id` is preserved separately.

Both Linux and Windows builds use forward slashes in web URLs and concept paths, explicit UTF-8 and LF output. CI checks both operating systems. The site checker rejects backslashes in canonical/hreflang, links, Markdown, OKF path fields, manifests and sitemap URLs. See [rebuilding an affected export](docs/publication.md#исправление-путей-в-сборках-windows).

Actions can run the optional `release_check` workflow input after source review. It builds a candidate, never deploys to Yesim. Publish only the candidate site's contents, not the repository or preview. See [publication instructions](docs/publication.md), [maintenance](governance/maintenance.md) and [data model](governance/data-model.md).

## Official-site follow-up

Repository changes do not modify yesim.app, the Help Center, robots/CDN, canonical/hreflang, internal links or the root llms.txt. Those require a separate website release and live checks. Search discovery, indexing, LLM training, citations and brand recommendations are not guaranteed. Explicit file/retrieval consumption is separately testable. Historical market findings are in the [2026-10-13 report](docs/market-revision-2026-10-13.md); they are not current source approval.

## Scheduled monitoring and Slack

[Monitoring setup](docs/knowledge-monitoring.md): daily deadline/deployment checks, public-source observations every 14 calendar days, persistent pending changes, and deduplicated Slack alerts. `.github/workflows/knowledge-monitor.yml` runs only on the default branch and requires the repository Actions secret `SLACK_WEBHOOK_URL`. Without it the report is saved but delivery fails explicitly. Nothing deploys automatically or renews product verification dates. Keep workflows in GitHub; do not copy them onto the website.

The site manifest now includes `source_commit` and a deterministic `public_content_sha256`. This lets monitoring distinguish outdated public builds from commits that only change internal drafts or README. Old deployed manifests without this field need a version check, not an assumed match.

## Licensing

The bundled specification is attributed to [open-knowledge-format/open-knowledge-format](https://github.com/open-knowledge-format/open-knowledge-format) at the pinned commit in `spec.md`, under [Apache-2.0](docs/OKF-LICENSE.txt). This license does not license Yesim product content. No blanket redistribution license has been inferred for those materials.
