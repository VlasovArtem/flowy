# 0067. Score screens by differing tiles, not by differing pixels

Status: Accepted
Date: 2026-12-30
Feature: 813_visual-tile-score
Supersedes: 0060 (in part: point 3, the pixel share as the score) | Superseded by: -

## Context
ADR 0060 scores a screen by the share of pixels that differ. Most pixels of a UI screen are background, which matches whatever the layout. In a real run a screen with another header, other rows and other filters scored 0.079. A `max_score` on that number passes wrong screens. The score must stay explainable in a criterion and need only Pillow.

## Decision
1. The default score is the share of content tiles that differ. Tiles are 32x32 px. A last strip narrower than 8 px joins the tile before it.
2. The difference of a tile is the mean, over its pixels, of the largest sRGB channel difference. A tile differs when that mean is above 8 of 255 at every shift of the actual image by up to 4 px in x and y. Pixels shifted in from outside the image are ignored.
3. A tile of one colour on both sides is no content tile when its difference is 8 or less. Above 8 it is a content tile that differs; it is decided without a shift. Without content tiles the score is 0.
4. `diff.png` outlines the differing tiles over the greyed reference.
5. `compare --metric pixels` keeps the score of ADR 0060. `run` always scores by tiles. Equal sizes and the one-colour error of ADR 0060 stay.

## Alternatives considered
- A lower `max_score` on the pixel share - the number does not rank screens by how wrong they are.
- SSIM - harder to explain, needs more packages (rejected in ADR 0060).
- A `metric` key per workspace - no workspace needs the old score in `run`.

## Consequences
- Good: the share of background no longer decides the score; small offsets and anti-aliasing do not count.
- Bad / cost: scores are higher than before, so a `max_score` chosen for the pixel share must be chosen again. A change with little contrast or few pixels in a tile (a missing thin divider) stays below the threshold. A difference that lies only in the outer 4 px of the image is not seen, because a shift moves it out.
- Neutral: about 1 s for a 2200x1440 pair.
- Follow-ups: check the threshold 8 on the first real captures.
