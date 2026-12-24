// Which of the two views of the run the page shows: the run as a tree (tree.js), or, with ?view=rows in the link, one row
// per agent (graph.js).
export const inRows = typeof location !== 'undefined' && new URLSearchParams(location.search).get('view') === 'rows';
