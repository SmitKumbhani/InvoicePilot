"use client";

import { useEffect, useRef, useState } from "react";
import { usePathname } from "next/navigation";

/**
 * Thin top progress bar for in-app navigation. Starts when an internal
 * link to a different page is clicked (after a short delay so fast
 * navigations don't flash it) and completes when the pathname changes.
 * Together with the route loading.tsx skeletons, this makes tab
 * switches visibly responsive from the moment of the click.
 */
export function NavigationProgress() {
  const pathname = usePathname();
  const [visible, setVisible] = useState(false);
  const [width, setWidth] = useState(0);
  const timers = useRef<number[]>([]);

  const clearTimers = () => {
    timers.current.forEach((timer) => window.clearTimeout(timer));
    timers.current = [];
  };

  // Navigation finished: complete the bar, then hide it.
  useEffect(() => {
    if (!visible) return;
    clearTimers();
    setWidth(100);
    const hide = window.setTimeout(() => {
      setVisible(false);
      setWidth(0);
    }, 250);
    timers.current.push(hide);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pathname]);

  useEffect(() => {
    const onClick = (event: MouseEvent) => {
      if (
        event.defaultPrevented ||
        event.button !== 0 ||
        event.metaKey ||
        event.ctrlKey ||
        event.shiftKey ||
        event.altKey
      ) {
        return;
      }
      const anchor = (event.target as HTMLElement).closest?.("a");
      if (!anchor) return;
      const href = anchor.getAttribute("href");
      if (!href || !href.startsWith("/") || anchor.target === "_blank") return;

      const targetPath = href.split(/[?#]/)[0];
      if (targetPath === window.location.pathname) return;

      clearTimers();
      // Delay showing so instant (cached/local) navigations don't flash.
      const show = window.setTimeout(() => {
        setVisible(true);
        setWidth(15);
        // Trickle towards 85% while waiting for the server.
        const trickle = window.setTimeout(() => setWidth(55), 150);
        const trickleMore = window.setTimeout(() => setWidth(85), 900);
        timers.current.push(trickle, trickleMore);
      }, 120);
      timers.current.push(show);
    };

    document.addEventListener("click", onClick, true);
    return () => {
      document.removeEventListener("click", onClick, true);
      clearTimers();
    };
  }, []);

  if (!visible) return null;

  return (
    <div
      className="pointer-events-none fixed inset-x-0 top-0 z-[100] h-0.5 bg-transparent"
      role="progressbar"
      aria-label="Loading page"
      aria-busy="true"
    >
      <div
        className="h-full bg-primary transition-[width] duration-500 ease-out"
        style={{ width: `${width}%` }}
      />
    </div>
  );
}
