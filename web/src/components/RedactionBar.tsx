import type { RedactionNotice } from '../lib/redaction';

interface RedactionBarProps {
  notice: RedactionNotice;
}

export function RedactionBar({ notice }: RedactionBarProps) {
  return (
    <div className="redaction-bar" role="status" aria-label="Document access restricted">
      <div className="redaction-stamp">Redacted — access withheld by role policy</div>
      <div className="redaction-detail">
        {notice.documentScope}: {notice.reason}
      </div>
    </div>
  );
}
