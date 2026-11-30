import { resolveBrand } from '@ury/core';

export function AgplAttribution() {
  const brand = resolveBrand({ name: 'Maximus POS', logo: '/assets/ury/Images/maximus-mark.svg' });
  const brandSourceUrl =
    typeof window !== 'undefined' &&
    typeof (window as { brand_source_url?: unknown }).brand_source_url === 'string'
      ? (window as { brand_source_url?: string }).brand_source_url?.trim() || ''
      : '';

  if (!brandSourceUrl) return null;

  return (
    <div className="border-t border-border/40 bg-white py-0.5 text-center text-[10px] leading-tight text-muted-foreground shrink-0">
      {brand.name} · AGPL-3.0 ·{' '}
      <a href={brandSourceUrl} className="underline">
        Source
      </a>
    </div>
  );
}
