// Swap from/to in the search form
document.querySelectorAll('[data-swap]').forEach((btn) => {
  btn.addEventListener('click', () => {
    const f = btn.form.elements;
    [f.from.value, f.to.value] = [f.to.value, f.from.value];
  });
});

// Hold countdown; reloads when time is up so the page shows the expired state
document.querySelectorAll('[data-countdown]').forEach((el) => {
  const end = new Date(el.dataset.countdown).getTime();
  const tick = () => {
    const s = Math.max(0, Math.round((end - Date.now()) / 1000));
    el.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
    if (s === 0) { clearInterval(timer); location.reload(); }
  };
  const timer = setInterval(tick, 1000);
  tick();
});

// Seat map: running total, seat limit, and a refresh of taken seats every 10 seconds.
// The page works without this script; the server checks everything again.
const map = document.querySelector('[data-seatmap]');
if (map) {
  const max = Number(map.dataset.max);
  const boxes = [...map.querySelectorAll('input[name=seats]')];
  const total = document.querySelector('[data-total]');
  const totalNpr = document.querySelector('[data-total-npr]');
  const chosen = document.querySelector('[data-chosen]');
  const go = document.querySelector('[data-continue]');

  const update = () => {
    const on = boxes.filter((b) => b.checked);
    boxes.forEach((b) => { if (!b.checked && !b.dataset.taken) b.disabled = on.length >= max; });
    const sum = on.reduce((s, b) => s + Number(b.dataset.fare), 0);
    total.textContent = '₹' + sum.toLocaleString('en-IN');
    totalNpr.textContent = sum ? '≈ NPR ' + Math.round(sum * 1.6).toLocaleString('en-IN') : '';
    chosen.textContent = on.map((b) => b.value).join(', ') || '—';
    go.disabled = on.length === 0;
  };
  map.addEventListener('change', update);
  update();

  setInterval(async () => {
    try {
      const res = await fetch(map.dataset.takenUrl);
      if (!res.ok) return;
      const taken = new Set((await res.json()).taken);
      boxes.forEach((b) => {
        const t = taken.has(b.value);
        if (t) b.checked = false;
        b.dataset.taken = t ? '1' : '';
        b.disabled = t;
        b.closest('.seat').classList.toggle('is-taken', t);
      });
      update();
    } catch (e) { /* offline for a moment; try again next time */ }
  }, 10000);
}

// Pay page: open Razorpay's checkout, then post its answer back for the server to verify.
const checkoutData = document.getElementById('checkout');
if (checkoutData && window.Razorpay) {
  const form = document.getElementById('paid-form');
  const options = JSON.parse(checkoutData.textContent);
  options.handler = (r) => {
    form.razorpay_payment_id.value = r.razorpay_payment_id;
    form.razorpay_signature.value = r.razorpay_signature;
    form.submit();
  };
  const open = () => new Razorpay(options).open();
  document.getElementById('pay-btn').addEventListener('click', open);
  open();
}
