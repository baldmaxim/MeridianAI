// @vitest-environment node

import { afterEach, describe, expect, it, vi } from 'vitest';
import { activateAppUpdate } from './activateAppUpdate';

class TestWorker extends EventTarget {
  state: ServiceWorkerState = 'installed';
  postMessage = vi.fn();

  changeState(state: ServiceWorkerState) {
    this.state = state;
    this.dispatchEvent(new Event('statechange'));
  }
}

afterEach(() => {
  vi.useRealTimers();
});

describe('app update', () => {
  it('sends SKIP_WAITING to the pending worker and waits for activation', async () => {
    vi.useFakeTimers();
    const waiting = new TestWorker();
    const ready = vi.fn();
    const applying = activateAppUpdate(waiting).then(ready);

    expect(waiting.postMessage).toHaveBeenCalledExactlyOnceWith({ type: 'SKIP_WAITING' });
    waiting.changeState('activating');
    await vi.advanceTimersByTimeAsync(5_000);
    expect(ready).not.toHaveBeenCalled();

    waiting.changeState('activated');
    await applying;
    expect(ready).toHaveBeenCalledOnce();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('waits if another tab already started activation', async () => {
    const active = new TestWorker();
    active.changeState('activating');
    const applying = activateAppUpdate(active);
    active.changeState('activated');

    await expect(applying).resolves.toBeUndefined();
    expect(active.postMessage).not.toHaveBeenCalled();
  });

  it('reports a timeout and lets the user retry with the worker ready', async () => {
    vi.useFakeTimers();
    const waiting = new TestWorker();
    const failed = expect(activateAppUpdate(waiting)).rejects.toThrow('activation timed out');
    await vi.advanceTimersByTimeAsync(15_000);
    await failed;

    waiting.changeState('activated');
    await expect(activateAppUpdate(waiting)).resolves.toBeUndefined();
    expect(vi.getTimerCount()).toBe(0);
  });
});
