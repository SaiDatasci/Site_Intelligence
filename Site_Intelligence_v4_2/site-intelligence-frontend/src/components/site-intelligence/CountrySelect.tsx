/**
 * Country typeahead — the user types a country NAME, the request carries ISO alpha-2.
 *
 * Replaces the free-text "Countries (ISO)" box, which required the operator to know that
 * Spain is "ES". Selections render as removable chips; the ISO codes never appear in the
 * UI but are what `onChange` emits, so the query pipeline below is unchanged.
 *
 * Keyboard: ↑/↓ move, Enter selects the highlighted option, Escape closes,
 * Backspace on an empty input removes the last chip.
 */
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { COUNTRIES, countryName, searchCountries, type Country } from "./countries";

interface Props {
  /** ISO alpha-2 codes, in selection order. */
  value: string[];
  /** id for the text input, so an external <label htmlFor=...> resolves. */
  inputId?: string;
  onChange: (codes: string[]) => void;
  placeholder?: string;
  maxSuggestions?: number;
  disabled?: boolean;
}

export function CountrySelect({ value, onChange, inputId, placeholder = "Type a country — e.g. Spain, United States",
                                maxSuggestions = 8, disabled = false }: Props) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const boxRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const listId = useId();

  const options = useMemo(
    () => searchCountries(query, value, maxSuggestions),
    [query, value, maxSuggestions],
  );

  useEffect(() => setActive(0), [query]);

  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, [open]);

  const add = (country: Country) => {
    if (!value.includes(country.code)) onChange([...value, country.code]);
    setQuery("");
    setOpen(false);
    inputRef.current?.focus();
  };

  const remove = (code: string) => onChange(value.filter((c) => c !== code));

  const onKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Backspace" && query === "" && value.length > 0) {
      remove(value[value.length - 1]);
      return;
    }
    if (!open || options.length === 0) {
      if (e.key === "ArrowDown" && query.trim()) setOpen(true);
      return;
    }
    if (e.key === "ArrowDown") { e.preventDefault(); setActive((i) => (i + 1) % options.length); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setActive((i) => (i - 1 + options.length) % options.length); }
    else if (e.key === "Enter") { e.preventDefault(); add(options[active]); }
    else if (e.key === "Escape") { setOpen(false); }
  };

  return (
    <div className="si-country" ref={boxRef}>
      <div className={`si-country-box${disabled ? " is-disabled" : ""}`} onClick={() => inputRef.current?.focus()}>
        {value.map((code) => (
          <span key={code} className="si-country-chip">
            {countryName(code)}
            <button type="button" aria-label={`Remove ${countryName(code)}`} onClick={(e) => { e.stopPropagation(); remove(code); }}>
              ×
            </button>
          </span>
        ))}
        <input
          ref={inputRef}
          id={inputId}
          value={query}
          disabled={disabled}
          placeholder={value.length === 0 ? placeholder : "Add another…"}
          onChange={(e) => { setQuery(e.target.value); setOpen(true); }}
          onFocus={() => { if (query.trim()) setOpen(true); }}
          onKeyDown={onKeyDown}
          role="combobox"
          aria-expanded={open && options.length > 0}
          aria-controls={listId}
          aria-autocomplete="list"
        />
      </div>
      {open && options.length > 0 && (
        <ul className="si-typeahead si-country-list" id={listId} role="listbox">
          {options.map((c, i) => (
            <li
              key={c.code}
              role="option"
              aria-selected={i === active}
              className={i === active ? "is-active" : undefined}
              onMouseEnter={() => setActive(i)}
              onMouseDown={(e) => { e.preventDefault(); add(c); }}
            >
              <span>{c.name}</span>
              <span className="si-muted">{c.code}</span>
            </li>
          ))}
        </ul>
      )}
      {open && query.trim().length > 0 && options.length === 0 && (
        <ul className="si-typeahead si-country-list" role="listbox" aria-live="polite">
          <li className="si-empty-option" role="presentation">
            No country matches “{query.trim()}” — {COUNTRIES.length} are available
          </li>
        </ul>
      )}
    </div>
  );
}
