// The same table can have an overlay, a classic horizontal scrollbar, or none.
// Expose its actual non-content height to CSS without touching scroll position.
export function scrollbarInset(element: HTMLDivElement | null) {
  if (!element) return;
  const measure = () => {
    element.style.setProperty("--list-inset", `${element.offsetHeight - element.clientHeight}px`);
  };
  measure();
  const observer = new ResizeObserver(measure);
  observer.observe(element);
  return () => observer.disconnect();
}
