"use client";

import { useEffect, useState } from "react";
import { usePathname } from "next/navigation";
import Link from "next/link";
import {
  SidebarContent,
  SidebarMenu,
  SidebarMenuItem,
  SidebarMenuButton,
} from "@/components/ui/sidebar";
import { BookCopy, FilePlus, Bird, Users, Package, LayoutDashboard, Loader2 } from "lucide-react";

const menuItems = [
  {
    href: "/dashboard",
    label: "Dashboard",
    icon: LayoutDashboard,
  },
  {
    href: "/",
    label: "Ledger",
    icon: BookCopy,
  },
  {
    href: "/customers",
    label: "Customers",
    icon: Users
  },
  {
    href: "/items",
    label: "Items",
    icon: Package
  },
  {
    href: "/invoices/new",
    label: "New Invoice",
    icon: FilePlus,
  },
];

export function AppSidebar() {
  const pathname = usePathname();
  // Optimistic pending tab: highlight + spinner from the moment of the
  // click, instead of waiting for the next page to finish loading.
  const [pendingHref, setPendingHref] = useState<string | null>(null);

  useEffect(() => {
    setPendingHref(null);
  }, [pathname]);

  const handleNavigate = (href: string) => {
    if (href !== pathname) {
      setPendingHref(href);
    }
  };

  return (
    <SidebarContent className="p-2">
      <div className="p-2 flex justify-center">
        <Link href="/" className="flex items-center gap-2 font-semibold font-headline">
            <Bird className="h-8 w-8 text-primary" />
        </Link>
      </div>
      <SidebarMenu>
        {menuItems.map((item) => {
          const isPending = pendingHref === item.href;
          return (
            <SidebarMenuItem key={item.href}>
              <SidebarMenuButton
                asChild
                isActive={pathname === item.href || isPending}
                tooltip={item.label}
              >
                <Link
                  href={item.href}
                  onClick={() => handleNavigate(item.href)}
                  aria-busy={isPending || undefined}
                  aria-current={pathname === item.href ? "page" : undefined}
                >
                  <item.icon />
                  <span>{item.label}</span>
                  {isPending && (
                    <Loader2 className="ml-auto h-4 w-4 animate-spin" aria-hidden="true" />
                  )}
                </Link>
              </SidebarMenuButton>
            </SidebarMenuItem>
          );
        })}
      </SidebarMenu>
    </SidebarContent>
  );
}
