import React, { useRef } from "react";

/** A disclosure menu that closes on Escape (focus back on its summary) and after a pick. */
export const Menu: React.FC<{ label: string; ariaLabel?: string; children: (close: () => void) => React.ReactNode }> = ({ label, ariaLabel, children }) => {
  const ref = useRef<HTMLDetailsElement>(null);
  const close = () => {
    if (ref.current) ref.current.open = false;
  };
  return (
    <details
      ref={ref}
      className="compare__menu"
      onKeyDown={(e) => {
        if (e.key !== "Escape" || !ref.current?.open) return;
        e.stopPropagation();
        close();
        ref.current.querySelector("summary")?.focus();
      }}
    >
      <summary className="btn" aria-label={ariaLabel}>{label}</summary>
      <fieldset>
        <legend className="sr-only">{label}</legend>
        {children(close)}
      </fieldset>
    </details>
  );
};

export default Menu;
