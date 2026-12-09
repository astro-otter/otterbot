# otterbot

Automated ingestion of published transient photometry into
[OTTER](https://github.com/astro-otter/otter).

On a schedule, otterbot:

1. finds new observational transient papers that present new data (Valency for
   discovery, NASA ADS for refereed status, bibcodes, and data links);
2. fetches their machine-readable data and converts it to OTTER JSON, with every
   value carrying `provenance` (`direct` / `derived` / `inferred`, with the
   supporting quote verified against the paper text);
3. uploads the result to the OTTER `vetting` collection for a human to approve.

See [docs/plan.md](docs/plan.md) for the design and build order.

Status: in development. The `otter` package changes this depends on (the
`provenance` schema field, corr_* and provenance columns in `from_csvs`, and the
photometry merge fix) are on the `otterbot-schema-provenance` branch of
`astro-otter/otter`.
