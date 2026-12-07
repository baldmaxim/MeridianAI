const SW_ACTIVATION_TIMEOUT_MS = 15_000;

type UpdateWorker = Pick<ServiceWorker, 'state' | 'postMessage' | 'addEventListener' | 'removeEventListener'>;

export async function activateAppUpdate(worker: UpdateWorker | null | undefined) {
  if (!worker || worker.state === 'activated') return;

  if (worker.state === 'installed') worker.postMessage({ type: 'SKIP_WAITING' });

  await new Promise<void>((resolve, reject) => {
    const finish = (error?: Error) => {
      clearTimeout(timeout);
      worker.removeEventListener('statechange', checkState);
      if (error) reject(error);
      else resolve();
    };
    const checkState = () => {
      if (worker.state === 'activated') finish();
      if (worker.state === 'redundant') finish(new Error('Service worker became redundant'));
    };
    const timeout = setTimeout(() => {
      finish(new Error('Service worker activation timed out'));
    }, SW_ACTIVATION_TIMEOUT_MS);
    worker.addEventListener('statechange', checkState);
    checkState();
  });
}
