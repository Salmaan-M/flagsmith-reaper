const flagsmith = require('@flagsmith/flagsmith');

function keywordSearch(query, catalog) {
  const q = String(query || '').trim().toLowerCase();
  return catalog
    .filter((item) => item.title.toLowerCase().includes(q))
    .map((item) => ({ ...item, mode: 'keyword', score: 1 }));
}

function semanticSearch(query, catalog, boost) {
  const tokens = String(query || '')
    .trim()
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean);

  return catalog
    .map((item) => {
      const haystack = `${item.title} ${(item.tags || []).join(' ')}`.toLowerCase();
      const hits = tokens.reduce((acc, tok) => acc + (haystack.includes(tok) ? 1 : 0), 0);
      return {
        ...item,
        mode: 'ai_semantic',
        score: Number((hits * boost).toFixed(2)),
      };
    })
    .filter((item) => item.score > 0)
    .sort((a, b) => b.score - a.score);
}

/**
 * Run catalog search. `ai_search_rollout` is an active progressive rollout
 * and must NOT be removed by automated flag-debt cleanup.
 */
function runSearch(query, catalog = []) {
  if (flagsmith.hasFeature('ai_search_rollout')) {
    const boost = Number(flagsmith.getValue('ai_search_rollout')) || 1.5;
    return semanticSearch(query, catalog, boost);
  }
  return keywordSearch(query, catalog);
}

module.exports = { runSearch };

