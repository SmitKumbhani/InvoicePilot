"use client";

import { useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { History, Loader2, Upload } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { useApi } from "@/lib/api";
import { useToast } from "@/hooks/use-toast";
import type { RestorePreview } from "@/lib/actions";

export function RestoreBackupDialog() {
  const router = useRouter();
  const { toast } = useToast();
  const { previewRestoreBackup, executeRestoreBackup } = useApi();
  const fileInputRef = useRef<HTMLInputElement>(null);

  const [open, setOpen] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<RestorePreview | null>(null);
  const [mode, setMode] = useState<"replace" | "merge">("replace");
  const [confirmText, setConfirmText] = useState("");
  const [isChecking, setIsChecking] = useState(false);
  const [isRestoring, setIsRestoring] = useState(false);

  const reset = () => {
    setFile(null);
    setPreview(null);
    setMode("replace");
    setConfirmText("");
  };

  const handleFileChange = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const selected = event.target.files?.[0];
    event.target.value = "";
    if (!selected) return;
    setFile(selected);
    setPreview(null);
    setConfirmText("");
    setIsChecking(true);
    try {
      const formData = new FormData();
      formData.append("file", selected);
      const result = await previewRestoreBackup(formData);
      setPreview(result);
    } catch (error) {
      const message = error instanceof Error ? error.message : "Unknown error";
      toast({ variant: "destructive", title: "Invalid Backup File", description: message });
      setFile(null);
    } finally {
      setIsChecking(false);
    }
  };

  const handleRestore = async () => {
    if (!file || !preview || confirmText !== "RESTORE") return;
    setIsRestoring(true);
    try {
      const formData = new FormData();
      formData.append("file", file);
      formData.append("mode", mode);
      formData.append("confirm", confirmText);
      const result = await executeRestoreBackup(formData);
      toast({
        title: "Restore Complete",
        description: `${result.counts?.invoices ?? 0} invoice(s), ${result.counts?.customers ?? 0} customer(s) restored (${mode}). Safety backup saved as ${result.safetyBackup}.`,
      });
      setOpen(false);
      reset();
      router.refresh();
    } catch (error) {
      const message = error instanceof Error ? error.message : "Unknown error";
      toast({ variant: "destructive", title: "Restore Failed", description: message });
    } finally {
      setIsRestoring(false);
    }
  };

  const counts = preview?.counts;
  const exportedAt = preview?.exportedAt
    ? new Date(preview.exportedAt).toLocaleString()
    : null;

  return (
    <>
      <Button variant="outline" onClick={() => setOpen(true)}>
        <History className="mr-2 h-4 w-4" />
        Restore Backup
      </Button>
      <Dialog
        open={open}
        onOpenChange={(next) => {
          if (!isRestoring) {
            setOpen(next);
            if (!next) reset();
          }
        }}
      >
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>Restore from Backup</DialogTitle>
            <DialogDescription>
              Upload an InvoicePilot backup zip. Before restoring, the current
              data is automatically backed up to Google Drive, so this can be
              undone.
            </DialogDescription>
          </DialogHeader>

          <input
            ref={fileInputRef}
            type="file"
            accept=".zip,application/zip"
            className="hidden"
            onChange={handleFileChange}
          />
          <Button
            variant="outline"
            onClick={() => fileInputRef.current?.click()}
            disabled={isChecking || isRestoring}
          >
            {isChecking ? (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            ) : (
              <Upload className="mr-2 h-4 w-4" />
            )}
            {file ? file.name : "Choose backup zip"}
          </Button>

          {preview && counts && (
            <div className="space-y-4">
              <div className="rounded-md border p-3 text-sm">
                <p className="font-medium">Backup contents</p>
                {exportedAt && (
                  <p className="text-muted-foreground">Taken: {exportedAt}</p>
                )}
                <p className="text-muted-foreground">
                  {counts.customers} customer(s) • {counts.items} item(s) •{" "}
                  {counts.invoices} invoice(s) • {counts.lineItems} line
                  item(s) • {counts.payments} payment(s) • {counts.allocations}{" "}
                  allocation(s)
                </p>
              </div>

              <div className="space-y-2">
                <Label>Restore mode</Label>
                <RadioGroup
                  value={mode}
                  onValueChange={(value) => setMode(value as "replace" | "merge")}
                >
                  <div className="flex items-start gap-2">
                    <RadioGroupItem value="replace" id="restore-replace" className="mt-1" />
                    <Label htmlFor="restore-replace" className="font-normal">
                      <span className="font-medium">Replace all</span> — delete
                      current data and restore exactly this backup.
                    </Label>
                  </div>
                  <div className="flex items-start gap-2">
                    <RadioGroupItem value="merge" id="restore-merge" className="mt-1" />
                    <Label htmlFor="restore-merge" className="font-normal">
                      <span className="font-medium">Merge</span> — update records
                      from the backup, keep anything newer that is not in it.
                    </Label>
                  </div>
                </RadioGroup>
              </div>

              <div className="space-y-2">
                <Label htmlFor="restore-confirm">
                  Type <span className="font-mono font-bold">RESTORE</span> to confirm
                </Label>
                <Input
                  id="restore-confirm"
                  value={confirmText}
                  onChange={(event) => setConfirmText(event.target.value)}
                  placeholder="RESTORE"
                  autoComplete="off"
                />
              </div>
            </div>
          )}

          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setOpen(false)}
              disabled={isRestoring}
            >
              Cancel
            </Button>
            <Button
              variant="destructive"
              onClick={handleRestore}
              disabled={!preview || confirmText !== "RESTORE" || isRestoring}
            >
              {isRestoring ? (
                <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              ) : null}
              {isRestoring ? "Restoring..." : "Restore"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
