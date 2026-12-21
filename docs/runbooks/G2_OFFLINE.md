# G2 offline evidence • no cutover

[Commissioning order](https://github.com/JosephJMWalker-MBA/box2/blob/8c821c5a362acb46f6a0292002128ece24f3349e/docs/runbooks/BOX2_COMMISSIONING.md) · [Delivery procedure](G2_DELIVERY.md) · [Quality procedure](G2_QUALITY.md) · [Disposable tests](../../tools/deploy/tests/test_g2_rehearsal.py)

This draft builds on #25 at 92a69a08. No edit to #25, #28, #29 or #30. The December 21 read-only check matched the 35-file c74ccbb inventory. Its two historical archives do not establish a current candidate restore. Preset IDs matched, including absence of 18, without proving positions or calibration. Prior standby readings do not establish show-load capacity.

## Installed-layout evidence

Use a full-history checkout and run `python3 -B -m unittest -v tools.deploy.tests.test_g2_rehearsal`. Each case rebuilds a pinned stack in a private temporary tree. Original bytes come from the base commit, including stage_director and the user unit. The fixture models regular code at 0644 and the stream entry point at 0755. The marker and nine private owner files are synthetic. No device path, installation argument, service, credential or media input is accepted.

| Case | Delivery | Quality |
|---|---|---|
| Originals replaced / new runtime files | 4 / 3 | 1 / 4 |
| Abrupt child exits after 0 through N replacements | 8 | 6 |
| Recovery after each exit | Exact file set, bytes and modes, all 35 hashes, repeated reverse | Same |
| Completed application | Owner ticker edited, recovery interrupted after first restore, retried successfully | Same |
| Drift refusal | Changed addition or corrupt backup prevents any reverse write | Same |

No power loss, mid-write partial sibling, filesystem journal replay, hostile race, real ACL or ownership, service restart, live recording continuity or device recovery was exercised. The rehearsal verifies committed path boundaries. It cannot certify the future executor. The source inverse from prepare_box2 is a distinct Git-tree check.

## Timing and incident investigation

The [#30 unit job](https://github.com/JosephJMWalker-MBA/box2/actions/runs/50736877907/job/156563012390) saw a 1.253702 s maximum fake-encoder frame gap against strict <0.75 s. The privacy assertions preceding that line succeeded. The maximum covers the entire run, including startup. Its timestamps were absent, so the failure cannot be localized to entry or expiry. The fixture supplies no camera IP, so the actual move function returns before hardware access. The renderer polls authority in-line every 0.5 s. That cadence alone cannot explain the missing frames. New G2-M5 output places gap edges and synthetic aim requests on the same monotonic timeline relative to the grant. Compare these before attributing delay to authority work, rendering or scheduling.

The same job rejected verification on Dec 21 for a Dec 18 package. The date guard reproduces this and accepts Dec 21 for Dec 28. The existing #25 rolling fixture supplies a future package date. Keep verification and rights checks unchanged.

The [integration job](https://github.com/JosephJMWalker-MBA/box2/actions/runs/50736877907/job/156563012037) retained only the diagnostic tail. Rebuilding R1+R2 on P1R gives 6b4f6871. Its pinned bench requires zero gap runs. The tail shows one run across four 10 ms windows, enough to violate that requirement. The truncated output cannot identify the first assertion or prove a specific underrun cause. The writer ranged from −100 to +50 ms. All 200 samples met ±150 ms, yet spread was 150 ms against a separate physical ceiling of 100 ms. Keep the earlier #10 evidence distinct.

The G2-P1R repeat uses the same 28 s run, 8 s warm-up and 250 ms every fifth frame. Compare measured and lifetime underruns, drops, repeated frames, resets, peak pipe wait, encoded gaps and writer offsets separately. Never substitute the studio bench's one-gap allowance for the pinned zero-gap assertion. Passing repeats cannot erase either failure. Only independent CP0–CP9 and physical acceptance can qualify P1R.

## Read-only observer

[Diagnostics](../../tools/m0/observe_twitch.py) add a fixed diagnostic label only for invalid_response. The pinned Helix adapter and delivery decisions remain unchanged. Run `python3 -B -m unittest tools.m0.tests.test_observe_twitch tools.jetson.tests.test_delivery_helix tools.jetson.tests.test_delivery_cycle` offline. Ten malformed responses at both 15 and 30 s intervals retain live → unknown → live, with no extra request. Only the synthetic test uses injected responses. No provider strings, IDs, URLs, tokens, payloads or exceptions are returned in the labels.

The earlier Mac wrapper double sleep explained skew. It cannot explain the corrected run's second unknown. The prior responses were not retained, so no specific parser fault can be assigned. Next separately authorized G1 should record only fixed labels, sample age, clock skew and independent playback. Check the observer pin before use. The existing Mac launcher remains pinned to #25 and will not acquire this change automatically. Unknown cannot trigger recovery. No prior observation establishes final VOD identity or quality over a whole session.
