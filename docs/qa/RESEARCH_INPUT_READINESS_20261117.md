# Retained-source research input readiness — 2026-11-17

**Offline, retrospective-source rehearsal; inputs not ready.** Code actually run: local `47a85b8929df0947e05c83b894622079af1a9cc8` (tree `881f0d370602cff7a03e5f3bc87495fc031778c6`); the previously handed-off candidate `5487242d140e9451343765a6a2bb1be2a8722ee0` adds documentation only. Target November 24, cutoff November 17 `21:26:46.541664Z`, local-day observation window November 10–16. All 13 values are null. This is not a prospective forecast or evidence of predictive usefulness.

The private [candidate manifest](/Users/sambezzant/chrome-ai-private/research-rehearsals/20261117-offline-03/candidate-manifest.json) SHA-256 `956d8a6e05eb436347a31346478e61df478cdeb88c7f9427fbd0ffbd20a11c29` binds the code, nine retained bodies and sidecars, ten newly archived seals, derived hashes, and the full input bundle. The bundle manifest SHA-256 is `113fe07263a3c154d18bf0d4fd3c3763e6fbc2be253d65fb48dad6e80913b68f`. A second offline replay using the already sealed captures and the same cutoff yielded that identical bundle hash. The commands and exact private paths are in `HANDOFF.md`.

## Per-series results

The source identifiers below map to full URLs, SHA-256 hashes, copied original sidecars and retrieval timestamps in the candidate manifest. `beyond_capture` means the retained body does not cover the full requested window; `missing_capture` does not establish that the agency has no observations.

| Required source and series | Retained response | Selector / input reason |
|---|---|---|
| USGS-14246900 discharge `00060/00003` | U1 | selected / `beyond_capture` |
| USGS-14246900 temperature `00010/00003` | U2 | `missing_capture`; retained response has no dated rows |
| USGS-14246900 turbidity `63680/00001` maximum | U3 | selected / `beyond_capture` |
| USGS-14246900 turbidity `63680/00002` minimum | U4 | selected / `beyond_capture` |
| USGS-14246900 turbidity `63680/00003` mean | U5 | `missing_capture`; retained response has no dated rows |
| USGS-14246900 turbidity `63680/00008` median | U6 | selected / `beyond_capture` |
| CO-OPS 9439040 E1 hourly water temperature | C1 | `missing_capture`; `corrected_daily_table_has_no_capture_seal` |
| NDBC 46029 WTMP | N1 | selected / `beyond_capture` |
| NDBC 46029 WSPD | N1 | selected / `beyond_capture` |
| NDBC 46029 WVHT | N1 | selected / `beyond_capture` |
| NDBC 46243 WTMP | N2 | selected / `beyond_capture` |
| NDBC 46243 WSPD | N2 | selected / `absent_series` |
| NDBC 46243 WVHT | N2 | selected / `beyond_capture` |

| ID | Original response-completion timestamp, UTC | Raw SHA-256 |
|---|---|---|
| U1 | 2026-11-15 17:46:29.109293 | `9ef392a5053b81a2ff4390b2cb524493c7d8913dbca9c361388a32942d922e8b` |
| U2 | 2026-11-15 17:46:29.503417 | `117fd67625fdde410e8faed0cb68b4e768eee00c61cd76928c54bad1465864f4` |
| U3 | 2026-11-15 17:46:23.818696 | `43375d5b7a53f37ad926187fc37dc720a8884056eddae3a553bed0540e4b59c6` |
| U4 | 2026-11-15 17:46:25.873142 | `0dbd452389a561389810c5ef5a84229f74588180f3d8e9fe914c7f9d1de42420` |
| U5 | 2026-11-15 17:46:30.457024 | `9aa7348c5b0b76b236263309d0e7810c9eeac69b0c444a4f1caf7f2498d43383` |
| U6 | 2026-11-15 17:46:28.087735 | `8f84c4fdf2324885ef6949718d04df0fa8874e74645dc8f89695e648e3e2617f` |
| C1 | **Unproven**; 2026-11-15 19:10:39.336646 is the legacy batch start | `c8be8ce8279546af02e40d0d8879fb43cccb353bc263c9711d8cbc47b8d0c3a1` |
| N1 | 2026-11-15 17:46:48.586463 | `2827ce1a403f88c4c44a9ef17ab2493aa6d91bcb87fa0d4652a753025d153358` |
| N2 | 2026-11-15 17:47:06.784649 | `8365f759068ab0252a4548d1c90151c1c933076e7a1fe6a98a895784fb0bd278` |

## Failure boundaries and recovery

- **Transport:** the earlier current capture failed DNS in the managed network-disabled environment; no TLS handshake or source response was obtained. The retained-data rehearsal made no network request. 06's handoff identifies no supported live network runtime; once one exists, use its documented one-request check and the bounded private smoke command in `HANDOFF.md`.
- **Missing and incomplete observations:** source responses U2/U5 contain no dated rows; N2 WSPD has no usable values in the requested window; nine series extend beyond the retained capture. None is zero-filled or substituted.
- **Temporal evidence:** the historical November 8 replay's later captures do not prove availability at that earlier cutoff. C1's legacy batch-start time is not a response-completion time, so the body is held. New local seals have actual November 17 archive times and cannot establish prior archival availability.
- **Malformed or unsupported data:** no malformed HTTP response was observed in these retained attempts. Mocked malformed top-level USGS bodies fail separately from a valid empty collection; source binding, station, units and seven-day checks remain in force.
- **Implementation defects fixed in the candidate:** older outside-year USGS rows no longer incorrectly reject the target year's window; future legacy CO-OPS captures timestamp each completed response while old sidecars remain untouched. Earlier source-host redirect and malformed-response handling fixes also remain in the candidate. No historical acceptance pins were changed.

On 2026-11-17, 17 targeted existing tests passed for unavailable sources, incomplete windows, malformed bodies, conflicting and duplicate captures, retry/recovery and stable replay; the separate duplicate-seal clock-preservation test also passed. Recomputed body, sidecar, seal, scientific-binding and derived-quality hashes matched all ten seals, with archive times no later than the recorded bundle cutoff. The full suite previously run against the identical implementation code was 550 passed and two unchanged old-checkpoint pin failures. These tests do not prove a live source response, prospective eligibility, model accuracy or independent acceptance of changed code.

## Later candidate — 06 finding repaired

The independent 05 review subsequently passed the bounded offline scope at `889bb71` (report `/Users/sambezzant/release-qa/20261117-retained-review/CHROME-REPORT-20261117-1348.md`); live and prospective readiness remained blocked. 06 then identified exception-text disclosure in the private source-smoke manifest. Code `64e7072d21d69a3f2d2d79f338970a2a78efe01a` replaces exception strings with bounded categories and distinguishes required TLS verification from a verified handshake. Synthetic canary, DNS, TLS, timeout and HTTP tests pass; privately retained HTTP response bodies are not automatically redacted. This newer code requires 05 review.

A fresh run using the same unchanged retained files produced `/Users/sambezzant/chrome-ai-private/research-rehearsals/20261117-offline-05/candidate-manifest.json`, SHA-256 `bfd2034c963d7bfa13d71e74c3a919a54abf5746f2709a6f144d56c53f51c75f`; bundle SHA-256 `000fc750f55312078f079cbc6eec7cab84af63f153acc1cb7578b7c2d851e049`. Target/window are unchanged; the real new cutoff is `2026-11-17T21:54:33.128277+00:00`. The manifest again reports 0/13 with the same individual reasons listed above. Nine originals/sidecars and ten seal/binding/derived links were checked; no live or prospective availability is asserted. The exact replay command and tests are in `HANDOFF.md`.
