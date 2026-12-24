//! Planned events to Linux input operations, and the background-mode rule.
//!
//! Background mode never touches the pointer or the keyboard: on Linux it
//! acts only through AT-SPI on the bound target's elements (`press #N`,
//! `type #N`, `focus #N`), so coordinate input is refused there. Drive mode
//! posts system input through XTest (X11) or the RemoteDesktop portal
//! (Wayland); both use the operations below.

use freefall_client_core::backend::Input;
use freefall_client_core::lines::Button;
use freefall_client_core::plan::PlannedEvent;
use freefall_client_core::privacy::TargetBinding;
use freefall_client_core::protocol::Mode;

use crate::keysyms;

#[derive(Debug, Clone, PartialEq)]
pub enum Op {
    /// Absolute pointer position in global points (X11 root pixels).
    Motion {
        x: f64,
        y: f64,
    },
    Button {
        button: Button,
        press: bool,
    },
    /// X button 4 to 7, `count` clicks.
    Scroll {
        x_button: u8,
        count: u32,
    },
    Key {
        keysym: u32,
        press: bool,
    },
    Sleep {
        ms: u64,
    },
}

pub fn ops(events: &[PlannedEvent]) -> Result<Vec<Op>, String> {
    let mut out = Vec::new();
    for e in events {
        match e {
            PlannedEvent::MouseMove { x, y } => out.push(Op::Motion { x: *x, y: *y }),
            PlannedEvent::MouseDown { button } => out.push(Op::Button {
                button: *button,
                press: true,
            }),
            PlannedEvent::MouseUp { button } => out.push(Op::Button {
                button: *button,
                press: false,
            }),
            PlannedEvent::Scroll { dx, dy } => {
                for (b, n) in keysyms::scroll_buttons(*dx, *dy) {
                    out.push(Op::Scroll { x_button: b, count: n });
                }
            }
            PlannedEvent::KeyDown { key } => out.push(Op::Key {
                keysym: keysyms::keysym(key)?,
                press: true,
            }),
            PlannedEvent::KeyUp { key } => out.push(Op::Key {
                keysym: keysyms::keysym(key)?,
                press: false,
            }),
            PlannedEvent::Unicode { text } => {
                for c in text.chars() {
                    let keysym = keysyms::char_keysym(c).ok_or("bad_command: control character in text")?;
                    out.push(Op::Key { keysym, press: true });
                    out.push(Op::Key { keysym, press: false });
                }
            }
            PlannedEvent::Sleep { ms } => out.push(Op::Sleep { ms: *ms }),
        }
    }
    Ok(out)
}

/// Points between two places of a held pointer, about this far apart.
const DRAG_STEP_PX: f64 = 24.0;
const DRAG_STEP_MS: u64 = 8;
/// A hand rests after it presses and before it lets go.
const DRAG_REST_MS: u64 = 60;

/// A drag the desktop believes. A pointer that jumps from the press to the
/// release in one event moves nothing: GNOME starts a window move or a drop
/// only after it saw the pointer travel with the button down. So a move with
/// a button held in the same batch goes through the points between, with a
/// rest at both ends. Everything else is unchanged.
pub fn glide(events: &[PlannedEvent]) -> Vec<PlannedEvent> {
    let mut out = Vec::with_capacity(events.len());
    let (mut at, mut down) = (None, 0u32);
    for e in events {
        match e {
            PlannedEvent::MouseMove { x, y } => {
                if let (true, Some((x0, y0))) = (down > 0, at) {
                    let steps = (f64::hypot(x - x0, y - y0) / DRAG_STEP_PX).ceil().clamp(2.0, 40.0) as u32;
                    out.push(PlannedEvent::Sleep { ms: DRAG_REST_MS });
                    for i in 1..steps {
                        let t = f64::from(i) / f64::from(steps);
                        out.push(PlannedEvent::MouseMove {
                            x: x0 + (x - x0) * t,
                            y: y0 + (y - y0) * t,
                        });
                        out.push(PlannedEvent::Sleep { ms: DRAG_STEP_MS });
                    }
                    out.push(e.clone());
                    out.push(PlannedEvent::Sleep { ms: DRAG_REST_MS });
                } else {
                    out.push(e.clone());
                }
                at = Some((*x, *y));
            }
            PlannedEvent::MouseDown { .. } => {
                down += 1;
                out.push(e.clone());
            }
            PlannedEvent::MouseUp { .. } => {
                down = down.saturating_sub(1);
                out.push(e.clone());
            }
            other => out.push(other.clone()),
        }
    }
    out
}

pub const BACKGROUND_REFUSAL: &str = "bad_command: background mode on Linux acts on elements only (press #N, type #N, focus #N); pointer and keys need drive mode";

/// Background and dry-run input: posts nothing. Drive mode gets a real backend.
pub struct ElementsOnly;

impl Input for ElementsOnly {
    fn name(&self) -> &'static str {
        "at-spi"
    }
    fn post(
        &mut self,
        _events: &[PlannedEvent],
        mode: Mode,
        _target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        match mode {
            Mode::Background => Err(BACKGROUND_REFUSAL.into()),
            Mode::Drive => Err("bad_command: drive mode was not set up for this session".into()),
            Mode::DryRun | Mode::Guide => Err("bad_command: this mode posts nothing".into()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_drag_travels_and_a_click_does_not() {
        use freefall_client_core::lines::parse;
        use freefall_client_core::plan::{Mapping, plan};

        let map = Mapping {
            region: [0.0, 0.0, 1000.0, 500.0],
            frame: [1000, 500],
        };
        let events = |s: &str| plan(&parse(s).unwrap(), &map).unwrap();
        let click = events("click 10 10");
        assert_eq!(glide(&click), click, "nothing is held while the pointer moves");

        let moves = |e: &[PlannedEvent]| -> Vec<(f64, f64)> {
            e.iter()
                .filter_map(|e| match e {
                    PlannedEvent::MouseMove { x, y } => Some((*x, *y)),
                    _ => None,
                })
                .collect()
        };
        let drag = glide(&events("drag 100 100 580 100"));
        let path = moves(&drag);
        assert_eq!(path.len(), 21, "the press, then 480 px in steps of 24");
        assert_eq!((path[0], path[20]), ((100.5, 100.5), (580.5, 100.5)), "pixel centres");
        assert!(
            path.windows(2)
                .skip(1)
                .all(|w| (w[1].0 - w[0].0 - 24.0).abs() < 1e-9 && w[1].1 == 100.5)
        );
        assert!(
            matches!(drag[2], PlannedEvent::Sleep { .. }),
            "it rests after the press"
        );
        assert!(
            matches!(drag[drag.len() - 2], PlannedEvent::Sleep { .. }),
            "and before it lets go"
        );
        assert!(matches!(drag[drag.len() - 1], PlannedEvent::MouseUp { .. }));
        assert_eq!(
            moves(&glide(&events("drag 0 0 999 499"))).len(),
            41,
            "a long drag has at most 40 steps"
        );
    }

    #[test]
    fn scroll_commands_keep_the_page_direction() {
        // Public #322: `scroll X Y DX DY` is in screenshot pixels, DY > 0
        // down. 120 px (the brain's NOTCH_PX) are one click.
        use freefall_client_core::lines::parse;
        use freefall_client_core::plan::{Mapping, plan};

        let map = Mapping {
            region: [0.0, 0.0, 128.0, 96.0],
            frame: [128, 96],
        };
        let scroll = |s: &str| ops(&plan(&parse(s).unwrap(), &map).unwrap()).unwrap();
        assert_eq!(
            scroll("scroll 64 48 0 360")[1..],
            [Op::Scroll { x_button: 5, count: 3 }]
        );
        assert_eq!(
            scroll("scroll 64 48 80 -120")[1..],
            [
                Op::Scroll { x_button: 4, count: 1 },
                Op::Scroll { x_button: 7, count: 1 },
            ]
        );
        assert_eq!(scroll("scroll 64 48 0 3")[1..], [Op::Scroll { x_button: 5, count: 1 }]);
        assert_eq!(
            scroll("scroll 64 48 -80000 0")[1..],
            [Op::Scroll {
                x_button: 6,
                count: 100
            }]
        );
    }

    #[test]
    fn events_to_ops() {
        let ev = vec![
            PlannedEvent::MouseMove { x: 10.5, y: 20.5 },
            PlannedEvent::MouseDown { button: Button::Left },
            PlannedEvent::MouseUp { button: Button::Left },
            PlannedEvent::Scroll { dx: 0, dy: -6 },
            PlannedEvent::KeyDown { key: "ctrl".into() },
            PlannedEvent::KeyUp { key: "ctrl".into() },
            PlannedEvent::Unicode { text: "é\n".into() },
            PlannedEvent::Sleep { ms: 5 },
        ];
        let o = ops(&ev).unwrap();
        assert_eq!(o[0], Op::Motion { x: 10.5, y: 20.5 });
        assert_eq!(o[3], Op::Scroll { x_button: 5, count: 2 });
        assert_eq!(
            o[4],
            Op::Key {
                keysym: 0xffe3,
                press: true
            }
        );
        assert_eq!(
            &o[6..10],
            &[
                Op::Key {
                    keysym: 0xe9,
                    press: true
                },
                Op::Key {
                    keysym: 0xe9,
                    press: false
                },
                Op::Key {
                    keysym: 0xff0d,
                    press: true
                },
                Op::Key {
                    keysym: 0xff0d,
                    press: false
                },
            ]
        );
        assert!(ops(&[PlannedEvent::KeyDown { key: "hyper".into() }]).is_err());
        assert!(ops(&[PlannedEvent::Unicode { text: "\u{7}".into() }]).is_err());
    }

    #[test]
    fn background_never_posts_coordinates() {
        let mut i = ElementsOnly;
        let r = i.post(&[PlannedEvent::MouseMove { x: 1.0, y: 1.0 }], Mode::Background, None);
        assert_eq!(r, Err(BACKGROUND_REFUSAL.into()));
        assert!(i.post(&[], Mode::Guide, None).is_err());
    }
}
