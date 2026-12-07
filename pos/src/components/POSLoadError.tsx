import { t } from '../i18n';
import { usePOSStore } from '../store/pos-store';

export default function POSLoadError({ error }: { error: string }) {
  const initializeApp = usePOSStore(state => state.initializeApp);
  const isInitializing = usePOSStore(state => state.isInitializing);
  return (
    <div className="flex items-center justify-center min-h-screen">
      <div className="text-center">
        <p className="text-xl font-semibold text-red-600 mb-2">{t('pos.failed_to_load')}</p>
        <p role="alert" className="text-gray-600">{error}</p>
        <button
          type="button"
          className="mt-4 px-4 py-2 bg-primary-600 text-white rounded-md hover:bg-primary-700"
          disabled={isInitializing}
          onClick={() => void initializeApp()}
        >
          {t('common.retry')}
        </button>
      </div>
    </div>
  );
}
