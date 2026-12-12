import { Skeleton, SkeletonText } from "@/components/ui/Skeleton";

/** Shown while a page's code arrives: the shape of a page, not a spinner. */
export default function Loading() {
  return (
    <div role="status" aria-label="Loading" className="flex flex-col gap-6 p-6 lg:p-8">
      <Skeleton width="16rem" height="1.75rem" />
      <SkeletonText lines={2} />
      <Skeleton height="18rem" />
    </div>
  );
}
