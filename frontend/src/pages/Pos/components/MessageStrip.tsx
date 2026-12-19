import type { ReactNode } from 'react';
import { Info, AlertTriangle, XCircle, CheckCircle2 } from 'lucide-react';
import { Button } from '@ury/ui';

const styles = {
  information: [Info, 'border-blue-300 bg-blue-50 text-blue-900'],
  warning: [AlertTriangle, 'border-amber-300 bg-amber-50 text-amber-900'],
  error: [XCircle, 'border-red-300 bg-red-50 text-red-900'],
  success: [CheckCircle2, 'border-green-300 bg-green-50 text-green-900'],
} as const;

interface MessageStripProps {
  id?: string;
  testId?: string;
  severity: keyof typeof styles;
  role?: 'status' | 'alert';
  title?: ReactNode;
  children?: ReactNode;
  action?: { label: string; onClick: () => void };
}

export default function MessageStrip({ id, testId, severity, role = 'status', title, children, action }: MessageStripProps) {
  const [Icon, colors] = styles[severity];
  return (
    <div
      id={id}
      role={role}
      data-testid={testId}
      data-severity={severity}
      className={`flex items-start gap-3 rounded-md border break-words p-3 ${colors}`}
    >
      <Icon className="mt-0.5 size-5 shrink-0" aria-hidden="true" />
      {title || action ? (
        <div className="min-w-0 flex-1 break-words">
          {title && <div className="font-semibold">{title}</div>}
          {children}
        </div>
      ) : (
        children
      )}
      {action && (
        <Button
          type="button"
          variant="link"
          size="sm"
          className="min-h-11 px-2 font-semibold"
          onClick={action.onClick}
        >
          {action.label}
        </Button>
      )}
    </div>
  );
}
