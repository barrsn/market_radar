# Performance model

## Design objective

The scanner separates broad-market discovery from expensive detailed setup evaluation.

## Online path

A quote snapshot is fetched in bounded batches. Only the ranked shortlist receives individual OHLCV requests. This prevents thousands of sequential chart requests and reduces rate-limit exposure.

Default controls:

- quote batch size: 80
- quote workers: 8
- detailed workers: 12
- detailed shortlist: 80
- online deadline: 60 seconds
- per-symbol timeout: 12 seconds
- cache TTL: 300 seconds

## Local path

A local direct scan may evaluate up to 10,000 symbols. Before workers start, the provider intersects the catalog with files available for the selected timeframe.

Default local deadline: 300 seconds.

## Synthetic benchmark in the build environment

The benchmark used one in-memory daily history repeatedly to isolate setup computation from disk and network latency:

| Detailed symbols | Setup pack | Elapsed |
|---:|---|---:|
| 250 | Opportunity Radar | 2.00 s |
| 1,000 | Opportunity Radar | 7.61 s |

These figures are not hardware-independent guarantees. Real performance depends on storage, file format, history length, provider latency, cache state and match density. A full 8,000-symbol local Opportunity Radar run is expected to take materially longer than a two-stage shortlist scan.

## Determinism

Timing metrics are excluded from rows used for deterministic comparison. For identical bars, request and configuration, row content and ordering are identical. `scan_id`, creation time and aggregate runtime are intentionally unique or environment-dependent.
