# 0060. Compare screens with Pillow and Playwright in a venv of their own

Status: Accepted
Date: 2026-12-28
Feature: 752_design-track
Supersedes: - | Superseded by: 0067 (in part: point 3)

## Context
`flowy-visual` must render an HTML mockup, capture one element, and compare two PNGs with a score that is the same on every run. flowy's only third-party package is `textual`, in the board's `.venv`. Most workspaces have no UI and must not pay for a browser.

## Decision
1. `flowy-visual` uses Pillow for images and Playwright with headless Chromium for captures.
2. `flowy-visual setup` installs both into `${XDG_DATA_HOME:-~/.local/share}/flowy/visual-venv`. Without them the command exits 2 and names `setup`. No other flowy command imports them.
3. The score is the share of pixels in which any sRGB channel differs by more than 16 of 255, after an embedded colour profile is converted to sRGB. Images of different sizes are an error, never scaled.
4. An image of one single colour is an error, so a failed capture cannot pass.

## Alternatives considered
- A PNG reader in plain Python - slow on 2x screens, and no colour profiles.
- Chrome's `--screenshot` flag - no element capture, no wait for fonts.
- A perceptual score (SSIM) - harder to explain in a criterion, needs more packages.
- The board's `.venv` - its launcher treats an existing folder as complete, and worktrees have their own.

## Consequences
- Good: one harness for every workspace; the same score on every run on one machine.
- Bad / cost: a browser download of some hundred MB per developer who uses the track; CI installs both.
- Neutral: scores from different machines can differ in font rendering.
- Follow-ups: revisit the tolerance after the first real images.
