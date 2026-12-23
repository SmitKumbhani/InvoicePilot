"use client";

import { createContext, useContext, useState, useCallback, type ReactNode } from "react";

export type LoaderProgress = {
  percent: number;
  message?: string;
  processed?: number;
  total?: number;
};

interface LoaderContextType {
  isLoading: boolean;
  progress: LoaderProgress | null;
  showLoader: (initialProgress?: LoaderProgress) => void;
  setLoaderProgress: (progress: LoaderProgress | null) => void;
  hideLoader: () => void;
}

const LoaderContext = createContext<LoaderContextType | undefined>(undefined);

export const useLoader = () => {
  const context = useContext(LoaderContext);
  if (!context) {
    throw new Error("useLoader must be used within a LoaderProvider");
  }
  return context;
};

export const LoaderProvider = ({ children }: { children: ReactNode }) => {
  const [isLoading, setIsLoading] = useState(false);
  const [progress, setProgress] = useState<LoaderProgress | null>(null);

  const showLoader = useCallback((initialProgress?: LoaderProgress) => {
    setProgress(initialProgress ?? null);
    setIsLoading(true);
  }, []);

  const setLoaderProgress = useCallback((nextProgress: LoaderProgress | null) => {
    setProgress(nextProgress);
  }, []);

  const hideLoader = useCallback(() => {
    setIsLoading(false);
    setProgress(null);
  }, []);

  return (
    <LoaderContext.Provider
      value={{ isLoading, progress, showLoader, setLoaderProgress, hideLoader }}
    >
      {children}
    </LoaderContext.Provider>
  );
};
