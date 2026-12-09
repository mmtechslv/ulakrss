import { cn } from "@/lib/utils";

interface BrandLogoProps {
  /** "full" includes the horse/RSS emblem + UlakRSS wordmark; "mark" is the square emblem only. */
  variant?: "full" | "mark";
  className?: string;
}

export function BrandLogo({ variant = "full", className }: BrandLogoProps) {
  const lightSrc = variant === "mark" ? "/logo-mark.png" : "/logo.png";
  const darkSrc = variant === "mark" ? "/logo-mark-dark.png" : "/logo-dark.png";

  return (
    <>
      <img
        src={lightSrc}
        alt="UlakRSS"
        className={cn("dark:hidden select-none object-contain", className)}
      />
      <img
        src={darkSrc}
        alt="UlakRSS"
        className={cn("hidden dark:block select-none object-contain", className)}
      />
    </>
  );
}
