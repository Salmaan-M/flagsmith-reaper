const flagsmith = require('@flagsmith/flagsmith');

/**
 * Calculate order totals and process checkout for a shopping cart.
 * Uses the `legacy_checkout_v1` flag while migrating away from v0 fallback.
 */
function processCheckout(cart = []) {
  if (!Array.isArray(cart) || cart.length === 0) {
    throw new Error('Cannot process checkout with an empty cart');
  }

  const subtotal = cart.reduce(
    (sum, item) => sum + Number(item.price || 0) * Number(item.qty || 1),
    0
  );

  if (flagsmith.hasFeature('legacy_checkout_v1')) {
    const tax = Number((subtotal * 0.08).toFixed(2));
    const shipping = subtotal >= 50 ? 0 : 5.99;
    const total = Number((subtotal + tax + shipping).toFixed(2));

    return {
      flow: 'legacy_v1',
      itemsCount: cart.reduce((count, item) => count + Number(item.qty || 1), 0),
      subtotal: Number(subtotal.toFixed(2)),
      tax,
      shipping,
      total,
      status: 'confirmed',
    };
  } else {
    // Deprecated v0 fallback path (no longer used at 100% rollout)
    return {
      flow: 'v0_fallback',
      itemsCount: cart.length,
      subtotal: Number(subtotal.toFixed(2)),
      tax: 0,
      shipping: 9.99,
      total: Number((subtotal + 9.99).toFixed(2)),
      status: 'pending_manual_review',
    };
  }
}

module.exports = { processCheckout };
