import { SquareCheckBig } from "lucide-react";

export default function SkuSelectionIcon({ count }: { count: number }) {
  return <span className="sku-selection-icon">
    <SquareCheckBig size={18} aria-hidden="true" />
    {count > 0 && <span className="sku-selection-count">{count}</span>}
  </span>;
}
