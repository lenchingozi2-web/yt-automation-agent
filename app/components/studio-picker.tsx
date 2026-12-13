import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown } from "lucide-react";

export type StudioPickerOption = { value: string; label: string };

type Props = {
  value: string;
  options: StudioPickerOption[];
  onChange: (value: string) => void;
  ariaLabel?: string;
  placeholder?: string;
  disabled?: boolean;
  required?: boolean;
};

export function StudioPicker({ value, options, onChange, ariaLabel, placeholder = "Choose an option", disabled, required }: Props) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const selected = options.find((option) => option.value === value);
  useEffect(() => {
    function close(event: PointerEvent) {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    }
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, []);
  return <div ref={root} className="studio-picker">
    <button type="button" className="studio-picker-trigger" aria-label={ariaLabel} aria-expanded={open} disabled={disabled} onClick={() => setOpen((current) => !current)}>
      <span>{selected?.label || placeholder}</span><ChevronDown size={16} aria-hidden="true" />
    </button>
    {required && !value && <input className="picker-required" tabIndex={-1} required aria-hidden="true" value="" onChange={() => undefined} />}
    {open && <div className="studio-picker-menu" role="listbox" aria-label={ariaLabel}>
      {options.map((option) => <button type="button" role="option" aria-selected={option.value === value} key={option.value} onClick={() => { onChange(option.value); setOpen(false); }}>
        <span>{option.label}</span>{option.value === value && <Check size={15} aria-hidden="true" />}
      </button>)}
    </div>}
  </div>;
}
