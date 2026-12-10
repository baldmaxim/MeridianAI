import { useCallback, useEffect, useRef, useState } from 'react';
import { useMeetingStore } from '../store/meetingStore';

export const SAVE_CONFIRM_TIMEOUT_MS = 20000;

type ToastType = 'success' | 'error';

interface IUseConfirmedSaveOptions {
  /** Отправляет finalize_meeting по WS */
  send: () => void;
  showToast: (message: string, type?: ToastType) => void;
  /** Пауза после результата, пока кнопка остаётся заблокированной */
  cooldownMs: number;
  timeoutMs?: number;
}

/**
 * «Сохранить встречу» с подтверждением сервера: успех — meeting_saved (meetingSavedId),
 * отказ — WS error (lastError), иначе таймаут. Без связи сообщение не отправляется.
 */
export const useConfirmedSave = ({
  send, showToast, cooldownMs, timeoutMs = SAVE_CONFIRM_TIMEOUT_MS,
}: IUseConfirmedSaveOptions) => {
  const [saving, setSaving] = useState(false);
  const cleanupRef = useRef<(() => void) | null>(null);
  const cooldownRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  // Размонтирование: отписка и таймеры
  useEffect(() => () => {
    cleanupRef.current?.();
    clearTimeout(cooldownRef.current);
  }, []);

  const save = useCallback(() => {
    if (saving) return;
    const st = useMeetingStore.getState();
    if (!st.isConnected) {
      showToast('Нет связи с сервером — встреча не сохранена. Дождитесь переподключения и нажмите ещё раз', 'error');
      return;
    }
    setSaving(true);

    // finish и cleanup вызываются позже подписки/таймера — к тому моменту они уже объявлены
    const finish = (message: string, type: ToastType) => {
      unsubscribe();
      clearTimeout(timeout);
      cleanupRef.current = null;
      showToast(message, type);
      cooldownRef.current = setTimeout(() => setSaving(false), cooldownMs);
    };
    cleanupRef.current = () => {
      unsubscribe();
      clearTimeout(timeout);
    };

    // Сбрасываем прошлые значения, чтобы повторный ответ с тем же id/текстом тоже был замечен
    st.setMeetingSavedId(null);
    st.setError(null);

    const unsubscribe = useMeetingStore.subscribe((state, prev) => {
      if (state.meetingSavedId !== null && state.meetingSavedId !== prev.meetingSavedId) {
        finish('Встреча сохранена', 'success');
      } else if (state.lastError !== null && state.lastError !== prev.lastError) {
        finish(`Встреча не сохранена: ${state.lastError}`, 'error');
      }
    });
    const timeout = setTimeout(
      () => finish('Сервер не подтвердил сохранение — нажмите ещё раз', 'error'),
      timeoutMs,
    );

    send();
  }, [saving, send, showToast, cooldownMs, timeoutMs]);

  return { saving, save };
};
