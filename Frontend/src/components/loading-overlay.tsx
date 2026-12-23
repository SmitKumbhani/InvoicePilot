"use client";

import React from "react";
import Loader from "@/components/ui/loader";
import { Progress } from "@/components/ui/progress";
import { useLoader } from "@/hooks/use-loader";

interface LoadingOverlayProps {
  isLoading: boolean;
}

const LoadingOverlay: React.FC<LoadingOverlayProps> = ({ isLoading }) => {
  const { progress } = useLoader();

  if (!isLoading) return null;

  if (progress) {
    const clampedPercent = Math.max(0, Math.min(100, Math.round(progress.percent)));
    return (
      <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-[1px]">
        <div className="w-full max-w-md rounded-lg border bg-card p-6 text-card-foreground shadow-lg space-y-4">
          <div className="space-y-1">
            <h3 className="text-base font-semibold leading-none">
              {progress.message || "Processing import..."}
            </h3>
            {typeof progress.total === "number" && progress.total > 0 && (
              <p className="text-xs text-muted-foreground">
                {(progress.processed ?? 0).toLocaleString()} of {progress.total.toLocaleString()} processed
              </p>
            )}
          </div>
          <Progress value={clampedPercent} className="h-3" />
          <div className="flex justify-end text-xs font-medium text-muted-foreground">
            {clampedPercent}%
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black bg-opacity-50">
      <Loader />
    </div>
  );
};

export default LoadingOverlay;
