"use client";

import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, Loader2 } from "lucide-react";
import { getBackupStatus, type BackupStatus } from "@/lib/actions";
import { cn } from "@/lib/utils";

/**
 * Shows when the newest Drive backup was taken. Turns amber when no
 * backup has landed in 36 hours, so a silently failing daily cron is
 * visible the next time the Ledger is opened.
 */
export function BackupStatusChip({ refreshKey = 0 }: { refreshKey?: number }) {
  const [status, setStatus] = useState<BackupStatus | null>(null);
  const [failed, setFailed] = useState(false);

  const load = useCallback(async () => {
    try {
      const result = await getBackupStatus();
      setStatus(result);
      setFailed(!result.ok);
    } catch {
      setFailed(true);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load, refreshKey]);

  if (!status && !failed) {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs text-muted-foreground">
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
        Checking backup…
      </span>
    );
  }

  const stale = failed || !status?.hasBackup || status.stale;
  const takenAt = status?.takenAt ? new Date(status.takenAt) : null;
  const label = failed
    ? "Backup status unknown"
    : !status?.hasBackup
      ? "No backup in Drive yet"
      : `Last backup: ${takenAt?.toLocaleString("en-IN", {
          day: "numeric",
          month: "short",
          hour: "numeric",
          minute: "2-digit",
        })}`;

  return (
    <span
      title={
        status?.filename
          ? `${status.filename} • ${status.backupCount} backup(s) in Drive`
          : undefined
      }
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-medium",
        stale
          ? "border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-200"
          : "border-emerald-300 bg-emerald-50 text-emerald-800 dark:border-emerald-700 dark:bg-emerald-950 dark:text-emerald-200"
      )}
    >
      {stale ? (
        <AlertTriangle className="h-3.5 w-3.5" />
      ) : (
        <CheckCircle2 className="h-3.5 w-3.5" />
      )}
      {label}
      {stale && status?.hasBackup ? " — overdue" : null}
    </span>
  );
}
