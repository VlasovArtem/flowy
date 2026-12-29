# Writing design references

Checklist for a reference that `flowy-visual run` can compare with the app. The `design` section is described in [config.md](config.md#design-design).

- Define design tokens once: CSS variables on `:root`, generated from the app theme where possible.
- Make the mockup window the app's real window size and fill it with the same fixture data as the app.
- Declare the charset (`<meta charset="utf-8">`) and use fonts that are installed or bundled.
- Scope the CSS so one screen's rules do not leak into another.
- Use only components the target UI kit can render.
- For native apps, build a component gallery binary that draws each screen with fixtures; it is the capture target.
- PNG references and app captures must be `size` x 2 pixels (captured at scale 2).
