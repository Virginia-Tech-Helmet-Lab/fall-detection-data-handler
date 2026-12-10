# Browser end-to-end frame-accuracy checks

Headless Chrome (Playwright cached Chromium) against a throwaway app instance/DB; never touches instance/fall_detection.db.

- `browser_frame_test.py VIDEO...`: random frame-midpoint seeks + playback; asserts barcode of presented frame == clock frame == target.
- `ui_label_test.py VIDEO...`: drives the labeling UI (arrows, go-to-frame, play/pause, End), saves labels, asserts saved frame_index == on-screen stamp.

    uvx --with playwright python scripts/e2e/ui_label_test.py /path/a.avi /path/b.mp4

Temp DB/proxies are written next to the script (variable `S`). Last run 2026-09-21: 646/646 seeks exact; 28/28 UI saves exact (KU Leuven, multicam 120 fps, Robinovich, Le2i).

Run with `BROWSER=firefox` or `BROWSER=chromium` (default). Firefox reports the seek target as the frame time
(`(i+0.5)/fps`), Chrome the frame start (`i/fps`); the app uses `floor(t*fps + 1e-3)`, correct for both.
During playback Firefox's clock leads the drawn picture by 1-2 frames, so saving is disabled while playing.
Last run 2026-09-22: Chrome and Firefox 28/28 UI saves exact, 0 mismatch banners; Firefox 258/258 paused seeks exact.

- `bbox_test.py`: synthetic videos with a white rectangle at known source pixels; finds it on screen, drags a box,
  checks the saved box (3 aspect ratios x 2 window sizes x zoom 1x/2x). Needs `--with numpy --with pillow`.
  Last run 2026-09-22: Chrome 9/9, Firefox 9/9, max error 3.25 source px (<1 screen px).
- `fall_flow_test.py`: the fall-centric workflow end to end (fall structure, snapping, `]` navigation, done checks).
  Last run 2026-09-22: 19/19 in Firefox and Chrome.
