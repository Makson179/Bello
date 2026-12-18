# README seam test

Three strips cut from one tall picture, stacked back to back.

### Before: plain `<img>`, a 6 px gap under each strip

<p>
<img src="./strip-1.png" width="100%">
<img src="./strip-2.png" width="100%">
<img src="./strip-3.png" width="100%">
</p>

### After: `align="top"`, no gap

<p>
<img src="./strip-1.png" width="100%" align="top">
<img src="./strip-2.png" width="100%" align="top">
<img src="./strip-3.png" width="100%" align="top">
</p>

All strips go in one `<p>` with no blank line between them: a blank line starts a new
paragraph, and paragraphs are 16 px apart.

### Theme-aware: `<picture>`, dark or light strips to match your GitHub theme

The strips below should say DARK in a dark theme and LIGHT in a light one, still with no
gap. Change the theme in GitHub settings, Appearance, then reload this page.

<p>
<picture><source media="(prefers-color-scheme: dark)" srcset="./strip-1-dark.png"><img src="./strip-1-light.png" width="100%" align="top" alt="strip 1"></picture>
<picture><source media="(prefers-color-scheme: dark)" srcset="./strip-2-dark.png"><img src="./strip-2-light.png" width="100%" align="top" alt="strip 2"></picture>
<picture><source media="(prefers-color-scheme: dark)" srcset="./strip-3-dark.png"><img src="./strip-3-light.png" width="100%" align="top" alt="strip 3"></picture>
</p>
