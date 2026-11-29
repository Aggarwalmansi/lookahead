# ADR 0007: ARC as the default result cache

- Status: accepted (provisional; the trace ablation is in Section 17 / day 11)
- Date: 2026-11-29
- PRD: Section 9.6

## Context

Committed E0 results can be served again across turns if the coherence
snoop still validates them. The cache is byte-bounded (128 MB). Agent
workloads mix a hot set (files re-read during an edit loop) with scans
(one-off reads of many files during exploration). Under LRU, a scan
evicts the hot set.

## Options

1. **LRU.** Simple, but not scan-resistant.
2. **LFU.** Scan-resistant, but slow to adapt when the hot set changes.
3. **ARC** (Megiddo and Modha, FAST 2003). It adapts between recency and
   frequency with ghost lists.

## Decision

- **ARC** is the default, with sizes in bytes (`engine.arc`).
- **LRU and LFU** share the same interface, for the ablation.
- **Bounds:** each ghost list is capped at the capacity, measured in
  remembered bytes.
- **Accounting:** byte counts are incremental, so operations are O(1)
  amortised. The day-9 benchmark found an O(n) version made the miss path
  7.7 ms at p99.
- **What is cached:** results whose read-set is files or listings, with a
  non-racy stamp. Tree and E1 results are not cached, because validating
  them costs a sweep.

## Consequences

- **Evidence so far.** A unit test shows ARC keeps a hot set through
  scans where LRU does not.
- **Still to do.** The real evidence, hit rates on replayed traces for all
  three, comes from the simulator (day 11). If ARC does not win there,
  this ADR is superseded.
