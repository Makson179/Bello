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
