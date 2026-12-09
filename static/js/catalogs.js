// Confirmation is a UI safeguard; authorization remains in the Django views.
document.addEventListener('submit', (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement) || !form.matches('.cat-delete-form')) return;
  const label = form.dataset.label || 'este registro';
  if (!window.confirm(`¿Eliminar «${label}»? Esta acción puede afectar registros relacionados.`)) {
    event.preventDefault();
  }
});
