import { useState } from 'react';
import { useMeetingStore } from '../store/meetingStore';
import { useAppUpdate } from '../hooks/useAppUpdate';
import styles from './AppUpdateBanner.module.css';
import { cx } from '../utils/cx';

/**
 * Плавающий тост поверх интерфейса: появляется по центру сверху, когда service worker
 * скачал новую версию фронтенда (needRefresh). Монтируется один раз в корне приложения —
 * он же регистрирует SW. «Обновить» перезагружает страницу после активации новой версии;
 * при активной записи (isListening) сначала спрашивает подтверждение. «Позже» скрывает тост.
 */
export function AppUpdateBanner() {
  const { updateAvailable, applyUpdate } = useAppUpdate();
  const isListening = useMeetingStore((s) => s.isListening);
  const [dismissed, setDismissed] = useState(false);
  const [status, setStatus] = useState<'idle' | 'updating' | 'failed'>('idle');

  if (!updateAvailable || dismissed) return null;

  const isUpdating = status === 'updating';
  const handleUpdate = async () => {
    if (
      isListening &&
      !window.confirm(
        'Идёт активная сессия. Обновление перезагрузит страницу и прервёт запись. Обновить сейчас?'
      )
    ) {
      return;
    }
    setStatus('updating');
    try {
      await applyUpdate();
      window.location.reload();
    } catch {
      setStatus('failed');
    }
  };

  return (
    <div className={cx('t-update-banner', styles.bar)}>
      <span className={styles.icon}>⬇</span>
      <div className={styles.body}>
        <span className={styles.title}>Доступно обновление приложения</span>
        {isListening && (
          <span className={styles.warn}>идёт запись — обновление прервёт сессию</span>
        )}
        {status === 'failed' && (
          <span className={styles.warn} role="alert">Не удалось обновить приложение. Попробуйте ещё раз.</span>
        )}
      </div>
      <div className={styles.actions}>
        <button type="button" onClick={handleUpdate} className={styles.update} disabled={isUpdating}>
          {isUpdating ? 'Обновляем…' : 'Обновить'}
        </button>
        <button type="button" onClick={() => setDismissed(true)} className={styles.dismiss} disabled={isUpdating}>
          Позже
        </button>
      </div>
    </div>
  );
}
