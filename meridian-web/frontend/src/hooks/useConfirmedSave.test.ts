import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { useMeetingStore } from '../store/meetingStore';
import { useConfirmedSave } from './useConfirmedSave';

const setup = () => {
  const send = vi.fn();
  const showToast = vi.fn();
  const hook = renderHook(() => useConfirmedSave({ send, showToast, cooldownMs: 100, timeoutMs: 1000 }));
  return { send, showToast, ...hook };
};

beforeEach(() => {
  vi.useFakeTimers();
  useMeetingStore.getState().reset();
});
afterEach(() => vi.useRealTimers());

describe('useConfirmedSave', () => {
  it('нет связи — ошибка, ничего не отправлено, кнопка свободна', () => {
    const { send, showToast, result } = setup();
    act(() => result.current.save());
    expect(send).not.toHaveBeenCalled();
    expect(showToast).toHaveBeenCalledWith(expect.stringContaining('Нет связи'), 'error');
    expect(result.current.saving).toBe(false);
  });

  it('meeting_saved — успех и освобождение после паузы', () => {
    useMeetingStore.getState().setConnected(true);
    const { send, showToast, result } = setup();
    act(() => result.current.save());
    expect(send).toHaveBeenCalledOnce();
    expect(result.current.saving).toBe(true);
    expect(showToast).not.toHaveBeenCalled();
    act(() => useMeetingStore.getState().setMeetingSavedId(7));
    expect(showToast).toHaveBeenCalledWith('Встреча сохранена', 'success');
    act(() => { vi.advanceTimersByTime(100); });
    expect(result.current.saving).toBe(false);
  });

  it('ошибка сервера — тост с текстом', () => {
    useMeetingStore.getState().setConnected(true);
    const { showToast, result } = setup();
    act(() => result.current.save());
    act(() => useMeetingStore.getState().setError('Нет прав'));
    expect(showToast).toHaveBeenCalledWith('Встреча не сохранена: Нет прав', 'error');
  });

  it('тишина — таймаут', () => {
    useMeetingStore.getState().setConnected(true);
    const { showToast, result } = setup();
    act(() => result.current.save());
    act(() => { vi.advanceTimersByTime(1000); });
    expect(showToast).toHaveBeenCalledWith(expect.stringContaining('не подтвердил'), 'error');
  });

  it('размонтирование отписывает от стора', () => {
    useMeetingStore.getState().setConnected(true);
    const { showToast, result, unmount } = setup();
    act(() => result.current.save());
    unmount();
    act(() => useMeetingStore.getState().setMeetingSavedId(1));
    act(() => { vi.advanceTimersByTime(5000); });
    expect(showToast).not.toHaveBeenCalled();
  });
});
