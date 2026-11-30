import { PackageOpen } from "lucide-react";

const SearchEmptyState = ({ searched, fillPanel = false }: { searched: boolean; fillPanel?: boolean }) => (
  <div className={`flex flex-col items-center px-6 text-center ${fillPanel ? "min-h-0 flex-1 justify-center-safe overflow-y-auto py-4" : "min-h-[410px] justify-center"}`}>
    <span className="flex h-12 w-12 items-center justify-center rounded-lg border border-[var(--border)] bg-[var(--surface-subtle)] text-[var(--muted)]">
      <PackageOpen size={22} aria-hidden="true" />
    </span>
    <h3 className="mt-4 text-sm font-semibold text-[var(--foreground)]">
      {searched ? "Nenhum resultado encontrado" : "Nenhum SKU pesquisado"}
    </h3>
    <p className="mt-1 max-w-sm text-xs leading-5 text-[var(--muted)]">
      {searched
        ? "Revise os filtros aplicados ou faça uma nova busca no campo superior."
        : "Pesquise um produto, modelo ou SKU para comparar ofertas entre as lojas monitoradas."}
    </p>
  </div>
);

export default SearchEmptyState;
