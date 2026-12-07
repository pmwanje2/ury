import { useEffect, useRef, useState } from 'react';
import { Button, Card, CardContent, Spinner } from '@ury/ui';
import { usePOSStore } from '../store/pos-store';
import { getOpenPosOpeningEntries, type OpenPosOpeningEntry } from '../lib/pos-closing-api';
import POSClosingDialog from '../components/POSClosingDialog';
import { t } from '../i18n';

export default function OpenEntries() {
  const { posProfile } = usePOSStore();
  const [entries, setEntries] = useState<OpenPosOpeningEntry[]>([]);
  const [selected, setSelected] = useState<string>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const deepLinkConsumed = useRef(false);

  useEffect(() => {
    let active = true;
    async function fetchEntries() {
      if (!posProfile?.name) {
        setLoading(false);
        return;
      }

      setLoading(true);
      setError(null);
      try {
        const data = await getOpenPosOpeningEntries(posProfile.name);
        if (!active) return;
        setEntries(data);
        if (!deepLinkConsumed.current) {
          deepLinkConsumed.current = true;
          const requestedId = new URLSearchParams(window.location.search).get('entry');
          const match = data.find(entry => entry.name === requestedId);
          if (match) setSelected(match.name);
        }
      } catch (err) {
        if (!active) return;
        console.error('Error fetching open entries:', err);
        setError(t('open_entries.error_load'));
      } finally {
        if (active) setLoading(false);
      }
    }

    fetchEntries();
    return () => { active = false; };
  }, [posProfile?.name]);

  const formatDate = (dateString: string) => {
    try {
      const date = new Date(dateString);
      return date.toLocaleDateString('en-US', {
        month: 'short',
        day: 'numeric',
        year: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      });
    } catch {
      return dateString;
    }
  };

  return (
    <div className="h-full overflow-y-auto p-6 bg-gray-50">
      <div className="max-w-6xl mx-auto">
        <h1 className="text-2xl font-semibold text-gray-900 mb-6">{t('open_entries.title')}</h1>

        <Card className="bg-white border border-border">
          <CardContent className="p-6">
            {error ? (
              <div className="text-center py-8">
                <p className="text-red-600 text-sm">{error}</p>
              </div>
            ) : loading ? (
              <div className="flex items-center justify-center py-8">
                <Spinner size="lg" />
              </div>
            ) : entries.length === 0 ? (
              <div className="text-center py-8">
                <p className="text-gray-600 text-sm">{t('open_entries.no_sessions')}</p>
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full border-collapse">
                  <thead>
                    <tr className="border-b border-border">
                      <th className="text-start px-4 py-3 font-semibold text-gray-700 text-sm">{t('open_entries.col_user')}</th>
                      <th className="text-start px-4 py-3 font-semibold text-gray-700 text-sm">{t('open_entries.col_period_start')}</th>
                      <th className="text-start px-4 py-3 font-semibold text-gray-700 text-sm">{t('open_entries.col_pos_profile')}</th>
                      <th aria-label={t('common.close')} />
                    </tr>
                  </thead>
                  <tbody>
                    {entries.map((entry) => (
                      <tr key={entry.name} className="border-b border-gray-100 hover:bg-gray-50 transition-colors">
                        <td className="px-4 py-3 text-gray-900 text-sm">{entry.user}</td>
                        <td className="px-4 py-3 text-gray-700 text-sm">{formatDate(entry.period_start_date)}</td>
                        <td className="px-4 py-3 text-gray-700 text-sm">{entry.pos_profile}</td>
                        <td><Button variant="chrome" onClick={() => setSelected(entry.name)}>{t('common.close')}</Button></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </CardContent>
        </Card>
        {selected && <POSClosingDialog open requiredOpeningId={selected} onOpenChange={open => { if (!open) setSelected(undefined); }}
          onClosingSubmitted={() => { setEntries(rows => rows.filter(row => row.name !== selected)); setSelected(undefined); }} />}
      </div>
    </div>
  );
}
