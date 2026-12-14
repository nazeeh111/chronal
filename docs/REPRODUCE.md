# Reproduce the numbers after a code change

A renderer edit changed Chronal's package fingerprint. That is enough to stop a strict replay, even when the evaluation code is identical. A numerical comparison answers a different question. Can the installed source recover the selection and every saved numerical path using the recorded inputs?

## Choose the question

| Command | What must agree |
| --- | --- |
| `chronal verify RUN` | The exact package source, complete manifests, recipe, saved selection, assistant handoff, ledgers, reports and CSVs. In a study, check the registration, observations, summary and CSV. |
| `chronal verify RUN --replay` | Everything above plus refitting, recomputation and comparison of every recorded region or seed. |
| `chronal reproduce RUN` | A fresh numerical evaluation under the installed source. Record both source fingerprints and environments. If the source differs, verify the old HTML bytes against their manifest only. |

A mismatch exits 2. The original files stay in place. None of these commands executes the archived scripts, replaces a hash or opens a previously unseen holdout. A plan alone has no results to reproduce. The input CSV of a development-only run is read to check the locked input. Only the development prefix reaches evaluation.

## Try the retained runs

Use the [source installation](../README.md#try-the-complete-workflow). From the checkout root, run

```sh
python -m chronal reproduce docs/presentation/worked-run
python -m chronal reproduce examples/demo
python -m chronal reproduce examples/selection-study
```

The worked and historical runs both select `trend60`. Their source fingerprints begin with `53ec7a03` and `9723bcd2` respectively. Each region starts a separate account with 100,000 fictional units.

| Saved region | Sessions | Strategies evaluated | Selected return | Equal weight | Selected fills |
| --- | ---: | ---: | ---: | ---: | ---: |
| Development | 376 | 5 | +1.7750% | −10.6099% | 137 |
| Holdout | 126 | 2 | −1.4610% | −4.5282% | 27 |

The second row records a loss even though the selected strategy finished 3.0673 percentage points ahead of the baseline. The [separate study](EXPERIMENT.md) retains all twelve seeds, 100 through 111. Only three selected candidates beat the baseline on holdout. The mean excess was −1.9884 percentage points.

Read `numerical_match` together with `source_matches`. The first can be true while the second is false. A successful comparison with changed source does not verify the rendering, reconstruct the historical environment, authenticate authorship or give a fresh unseen test.

To inspect the original display, use the [archived worked example](presentation/README.md), including its matching source. To create an independent new report, choose a **new** output directory.

```sh
python -m chronal demo --out fresh-seed-17
python -m chronal verify fresh-seed-17 --replay
```

The new demo uses the current code fingerprint. Keep the old directory as the provenance record. To compare another dataset, preserve its original input, declarations and candidate set. Do not change a saved plan's source or environment to make verification pass.

## What is compared

1. Check each manifest, the registered inputs, semantic data fingerprint, candidate inventory, selection rule, trading assumptions, session boundaries and chronological order.
2. Reconstruct the development-only review packet from the exact registered inputs and results. New packets keep `data_metadata` empty because that field can contain arbitrary author notes. Legacy packets retain their original provenance. Treat those as private. Candidate names, settings and summary metrics can also be sensitive.
3. Reconcile each session's cash, holdings, costs and marked value against the input data. Regenerate CSVs. Recompute fit records, complete simulation traces, fold diagnostics, selected strategy, paired intervals and stress results. Stop at the last **recorded** region.
4. For a study, check observations against the actual CSV and derive the summary. Then re-evaluate every registered seed and compare every result. The twelve-seed route takes longer than the two-region case.

The comparison requires matching types, field sets, row order, integer counts and Boolean flags. Floating results use an absolute tolerance of `1e-8 + 1e-10 × abs(recorded)` per value. The saved spec, packet and plan must agree exactly. The comparison stops at the first differing field. Errors such as `development.results.trend60.simulation...` identify the affected path. Recover the matching original bundle and compare versions before drawing conclusions.

## Design and limits

[DVC reproduction](https://doc.dvc.org/command-reference/repro) tracks dependencies and supports forced regeneration. [MLflow tracking](https://mlflow.org/docs/latest/ml/tracking/) organizes parameters and outputs by run. Chronal keeps these identities local and checks the archived evidence without updating it. Each later experiment gets its own directory.

[Expanding time splits with a gap](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html) and [walk-forward evaluation](https://www.quantconnect.com/docs/v2/writing-algorithms/optimization/walk-forward-optimization) inform the timing boundary. The [backtest overfitting literature](https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf) motivates retaining all tried candidates and negative outcomes. These examples measure simulation behavior on one synthetic generator. There is no adjustment for unrecorded searches and no live performance claim.
