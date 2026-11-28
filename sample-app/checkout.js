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
}

module.exports = { processCheckout };
