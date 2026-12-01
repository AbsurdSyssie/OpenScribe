const transferDialog = document.querySelector('dialog[data-team-transfer-dialog]');

if (transferDialog && typeof transferDialog.showModal === 'function') {
  transferDialog.close();
  transferDialog.showModal();
  const back = transferDialog.querySelector('[data-team-transfer-close]');
  if (back) {
    transferDialog.addEventListener('cancel', (event) => {
      event.preventDefault();
      window.location.assign(back.href);
    });
  }
}
