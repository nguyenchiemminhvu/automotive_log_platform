import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import type { KeyboardEvent, MouseEvent, PointerEvent } from 'react';
import { createPortal } from 'react-dom';
import { ChevronDown, ChevronRight, Download, LoaderCircle, Send, type LucideIcon } from 'lucide-react';
import { SEND_TARGETS, type SendTarget } from './targets';

const MENU_WIDTH = 180;
const HOVER_CLOSE_MS = 250;

interface Props {
  /** The running action: 'download' or a send target's ID. */
  busy: string | null;
  disabled: boolean;
  /** Why sending is not allowed, if it is not. */
  sendBlocked?: string;
  onDownload: () => void;
  onSend: (target: SendTarget) => void;
}

const menuItems = (menu: Element) =>
  Array.from(menu.querySelectorAll<HTMLElement>(':scope > [role="menuitem"], :scope > [role="none"] > [role="menuitem"]'));

export function ReportMenu({ busy, disabled, sendBlocked, onDownload, onSend }: Props) {
  const [position, setPosition] = useState<{ top: number; left: number; flip: boolean }>();
  const [subOpen, setSubOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const submenu = useRef<HTMLDivElement>(null);
  const timer = useRef<number>();
  const pointer = useRef('');
  const pendingFocus = useRef<'first' | 'last' | 'sub'>();
  const menuId = useId();
  const submenuId = useId();
  const open = Boolean(position);

  const close = useCallback(() => {
    window.clearTimeout(timer.current);
    pendingFocus.current = undefined;
    setPosition(undefined);
    setSubOpen(false);
  }, []);

  const show = (focus?: 'first' | 'last') => {
    window.clearTimeout(timer.current);
    if (disabled) return;
    if (menu.current) {
      if (focus) menuItems(menu.current).at(focus === 'first' ? 0 : -1)?.focus();
      return;
    }
    const rect = trigger.current!.getBoundingClientRect();
    const left = Math.max(8, Math.min(rect.left, window.innerWidth - MENU_WIDTH - 8));
    pendingFocus.current = focus;
    setPosition({ top: rect.bottom + 3, left, flip: left + 2 * MENU_WIDTH > window.innerWidth });
    // Progress is shown on the selected item, which may be in the submenu.
    setSubOpen(SEND_TARGETS.some((target) => target.id === busy));
  };

  const showSubmenu = (focus: boolean) => {
    if (sendBlocked) return;
    if (focus && submenu.current) menuItems(submenu.current)[0]?.focus();
    else if (focus) pendingFocus.current = 'sub';
    setSubOpen(true);
  };

  const hideSubmenu = () => {
    menu.current?.querySelector<HTMLElement>('[aria-haspopup="menu"]')?.focus();
    setSubOpen(false);
  };

  useLayoutEffect(() => {
    const focus = pendingFocus.current;
    const list = focus === 'sub' ? submenu.current : menu.current;
    if (!focus || !list) return;
    pendingFocus.current = undefined;
    menuItems(list).at(focus === 'last' ? -1 : 0)?.focus();
  });

  useEffect(() => {
    if (disabled) close();
  }, [disabled, close]);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  useEffect(() => {
    if (!open) return;
    const outside = (event: Event) => {
      const node = event.target as Node;
      if (!menu.current?.contains(node) && !trigger.current?.contains(node)) close();
    };
    document.addEventListener('pointerdown', outside, true);
    window.addEventListener('resize', close);
    return () => {
      document.removeEventListener('pointerdown', outside, true);
      window.removeEventListener('resize', close);
    };
  }, [open, close]);

  // Hover opens the menu for a mouse only; touch and pen use tap.
  const hover = {
    onPointerEnter: (e: PointerEvent) => { if (e.pointerType === 'mouse') show(); },
    onPointerLeave: (e: PointerEvent) => {
      if (e.pointerType !== 'mouse') return;
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => {
        if (!menu.current?.querySelector(':focus-visible')) close();
      }, HOVER_CLOSE_MS);
    },
  };

  const onTriggerClick = (e: MouseEvent) => {
    if (e.detail === 0) show('first'); // Enter or Space
    else if (pointer.current === 'mouse' || !open) show(); // Hover already opened it for a mouse.
    else close();
  };

  const onTriggerKeyDown = (e: KeyboardEvent) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') show(e.key === 'ArrowDown' ? 'first' : 'last');
    else if (e.key === 'Escape' && open) close();
    else return;
    e.preventDefault();
    e.stopPropagation();
  };

  const onMenuKeyDown = (e: KeyboardEvent) => {
    if (e.key === 'Tab') {
      trigger.current?.focus();
      close();
      return;
    }
    // The workspace shortcuts (N, O, Esc…) must not fire from inside the menu.
    e.stopPropagation();
    const target = e.target as HTMLElement;
    const list = target.closest('[role="menu"]')!;
    const items = menuItems(list);
    const index = items.indexOf(target);
    const move = (next: number) => items[(next + items.length) % items.length]?.focus();
    const nested = list !== menu.current;
    if (e.key === 'ArrowDown') move(index + 1);
    else if (e.key === 'ArrowUp') move(index - 1);
    else if (e.key === 'Home') move(0);
    else if (e.key === 'End') move(-1);
    else if (e.key === 'ArrowRight' && target.ariaHasPopup) showSubmenu(true);
    else if ((e.key === 'ArrowLeft' || e.key === 'Escape') && nested) hideSubmenu();
    else if (e.key === 'Escape') {
      trigger.current?.focus();
      close();
    } else return;
    e.preventDefault();
  };

  const run = (action: () => void) => {
    if (busy) return;
    trigger.current?.focus();
    close();
    action();
  };

  const item = (id: string, label: string, Icon: LucideIcon, action: () => void, title?: string) => (
    <button key={id} type="button" role="menuitem" tabIndex={-1} className="report-item" title={title}
      aria-disabled={Boolean(busy)} aria-busy={busy === id} onClick={() => run(action)}>
      {busy === id ? <LoaderCircle size={13} className="spin" /> : <Icon size={13} />}
      <span>{label}</span>
      {busy === id && <small>{id === 'download' ? 'Preparing…' : 'Sending…'}</small>}
    </button>
  );

  return (
    <>
      <button ref={trigger} type="button" className="btn" disabled={disabled} aria-haspopup="menu" aria-expanded={open}
        aria-controls={open ? menuId : undefined} onClick={onTriggerClick} onKeyDown={onTriggerKeyDown}
        onPointerDown={(e) => { pointer.current = e.pointerType; }} {...hover}>
        {busy ? <LoaderCircle size={12} className="spin" /> : <Download size={12} />} Report <ChevronDown size={11} />
      </button>
      {position && createPortal(
        <div ref={menu} id={menuId} role="menu" aria-label="Report" className="report-menu"
          style={{ top: position.top, left: position.left }} onKeyDown={onMenuKeyDown} {...hover}>
          <div role="none" onPointerEnter={(e) => { if (e.pointerType === 'mouse') setSubOpen(false); }}>
            {item('download', 'Download', Download, onDownload,
              'HTML report of all extracted windows in this session, plus its AI Insight result if there is one')}
          </div>
          <div role="none" className="report-sub"
            onPointerEnter={(e) => { if (e.pointerType === 'mouse') showSubmenu(false); }}>
            <button type="button" role="menuitem" tabIndex={-1} className="report-item" title={sendBlocked}
              aria-haspopup="menu" aria-expanded={subOpen} aria-controls={subOpen ? submenuId : undefined}
              aria-disabled={Boolean(sendBlocked)}
              onClick={(e) => {
                if (subOpen && e.detail !== 0 && pointer.current !== 'mouse') setSubOpen(false);
                else showSubmenu(e.detail === 0);
              }}
              onPointerDown={(e) => { pointer.current = e.pointerType; }}>
              <Send size={13} />
              <span>Send via…</span>
              <ChevronRight size={13} className="report-more" />
            </button>
            {subOpen && (
              <div ref={submenu} id={submenuId} role="menu" aria-label="Send via"
                className={`report-menu report-submenu${position.flip ? ' flip' : ''}`}>
                {SEND_TARGETS.map((target) => item(target.id, target.label, target.icon, () => onSend(target)))}
              </div>
            )}
          </div>
        </div>,
        document.body,
      )}
    </>
  );
}
