import { cn } from '../../lib/utils';

interface BadgeProps extends React.HTMLAttributes<HTMLSpanElement> {
  variant?: 'default' | 'success' | 'warning' | 'danger' | 'outline';
}

export function Badge({ className, variant = 'default', ...props }: BadgeProps) {
  return (
    <span
      className={cn(
        'inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium',
        variant === 'default' && 'bg-accent-soft text-accent-soft-fg',
        variant === 'success' && 'bg-success-soft text-success-soft-fg',
        variant === 'warning' && 'bg-warning-soft text-warning-soft-fg',
        variant === 'danger' && 'border border-danger-text text-danger-text',
        variant === 'outline' && 'border border-line-input text-fg-muted',
        className
      )}
      {...props}
    />
  );
}
