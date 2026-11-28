const assert = require('node:assert/strict');
const Module = require('node:module');

// Lightweight in-memory Flagsmith stub so `node sample-app/test.js` runs
// without requiring network access or external dependencies.
const mockFlags = {
  legacy_checkout_v1: { enabled: true, value: null },
  dark_mode_beta: { enabled: false, value: null },
  ai_search_rollout: { enabled: true, value: '2.0' },
};

const mockClient = {
  hasFeature(name) {
    return Boolean(mockFlags[name] && mockFlags[name].enabled);
  },
  isFeatureEnabled(name) {
    return Boolean(mockFlags[name] && mockFlags[name].enabled);
  },
  getValue(name) {
    return mockFlags[name] ? mockFlags[name].value : null;
  },
};

const originalLoad = Module._load;
Module._load = function patchedLoad(request, parent, isMain) {
  if (request === '@flagsmith/flagsmith') {
    return mockClient;
  }
  return originalLoad.call(this, request, parent, isMain);
};

const { processCheckout } = require('./checkout');
const { getThemeConfig } = require('./theme');
const { runSearch } = require('./search');

function runTests() {
  // 1. Checkout flow (legacy_checkout_v1 enabled path)
  const order = processCheckout([
    { sku: 'A1', price: 25, qty: 2 },
    { sku: 'B2', price: 10, qty: 1 },
  ]);
  assert.equal(order.flow, 'legacy_v1');
  assert.equal(order.itemsCount, 3);
  assert.equal(order.subtotal, 60);
  assert.equal(order.tax, 4.8);
  assert.equal(order.shipping, 0);
  assert.equal(order.total, 64.8);
  assert.equal(order.status, 'confirmed');
  assert.throws(() => processCheckout([]), /empty cart/);

  // 2. Theme config (dark_mode_beta disabled -> live non-beta branch)
  const defaultTheme = getThemeConfig();
  assert.equal(defaultTheme.theme, 'light');
  assert.equal(defaultTheme.betaBanner, false);
  assert.equal(defaultTheme.background, '#ffffff');

  const customTheme = getThemeConfig({ theme: 'high-contrast' });
  assert.equal(customTheme.theme, 'high-contrast');
  assert.equal(customTheme.betaBanner, false);

  // 3. Active rollout flag (ai_search_rollout must still toggle dynamically)
  const catalog = [
    { id: 1, title: 'Feature Flag Guide', tags: ['flags', 'release'] },
    { id: 2, title: 'Coffee Mug', tags: ['merch'] },
  ];

  mockFlags.ai_search_rollout = { enabled: true, value: '2.0' };
  const aiResults = runSearch('flags', catalog);
  assert.equal(aiResults.length, 1);
  assert.equal(aiResults[0].mode, 'ai_semantic');
  assert.equal(aiResults[0].score, 2);

  mockFlags.ai_search_rollout = { enabled: false, value: null };
  const kwResults = runSearch('Guide', catalog);
  assert.equal(kwResults.length, 1);
  assert.equal(kwResults[0].mode, 'keyword');

  console.log('All sample-app tests passed!');
}

runTests();

