/** The source credit and link to display with this posting. */
export type Credit = { label: string; url: string };

export function CreditLink({ credit, className }: { credit?: Credit | null; className?: string }) {
  if (!credit) return null;
  return (
    <a href={credit.url} target="_blank" rel="noopener noreferrer" className={className ?? "text-xs text-muted underline"}>
      {credit.label}
    </a>
  );
}
