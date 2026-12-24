//! The AT-SPI bus over zbus (Linux only): the registry's applications, the
//! pid behind each connection, and per-object Accessible, Component, Text,
//! Action and EditableText calls. The walk rules live in `atspi`.
//!
//! Never run on real Linux by its author: cross-checked from macOS; the Xvfb
//! end-to-end test exercises it against at-spi2-core and a GTK app.

use std::time::Duration;

use serde::Serialize;
use serde::de::DeserializeOwned;
use zbus::blocking::Connection;
use zbus::zvariant::{DynamicType, OwnedObjectPath, OwnedValue, Type, Value};

use crate::atspi::{NodeInfo, ObjRef, Source, press_action_index};

const REGISTRY: &str = "org.a11y.atspi.Registry";
const ROOT: &str = "/org/a11y/atspi/accessible/root";
const ACCESSIBLE: &str = "org.a11y.atspi.Accessible";
const COMPONENT: &str = "org.a11y.atspi.Component";
const TEXT: &str = "org.a11y.atspi.Text";
const EDITABLE: &str = "org.a11y.atspi.EditableText";
const ACTION: &str = "org.a11y.atspi.Action";
/// ATSPI_COORD_TYPE_SCREEN.
const COORD_SCREEN: u32 = 0;
/// A busy application must not stall the client.
const CALL_TIMEOUT: Duration = Duration::from_millis(1500);

fn e<E: std::fmt::Display>(err: E) -> String {
    format!("at-spi: {err}")
}

pub struct DbusSource {
    conn: Connection,
}

impl DbusSource {
    /// Connect to the accessibility bus (its address comes from the session
    /// bus), turning toolkit accessibility on for apps that wait for it.
    /// Called for Private mode (an element table of the bound target) and for
    /// Drive (`FocusWatch`); other full-screen sessions never connect, so they
    /// never switch it on.
    pub fn connect() -> Result<DbusSource, String> {
        let session = Connection::session().map_err(e)?;
        // org.a11y.Status.IsEnabled = true: GTK4 and Qt only expose their
        // trees once an assistive technology is announced. Best effort.
        let _ = session.call_method(
            Some("org.a11y.Bus"),
            "/org/a11y/bus",
            Some("org.freedesktop.DBus.Properties"),
            "Set",
            &("org.a11y.Status", "IsEnabled", Value::from(true)),
        );
        let address: String = session
            .call_method(
                Some("org.a11y.Bus"),
                "/org/a11y/bus",
                Some("org.a11y.Bus"),
                "GetAddress",
                &(),
            )
            .map_err(e)?
            .body()
            .deserialize()
            .map_err(e)?;
        let conn = zbus::blocking::connection::Builder::address(address.as_str())
            .map_err(e)?
            .method_timeout(CALL_TIMEOUT)
            .build()
            .map_err(e)?;
        Ok(DbusSource { conn })
    }

    fn call<B, R>(&self, dest: &str, path: &str, iface: &str, method: &str, body: &B) -> Result<R, String>
    where
        B: Serialize + DynamicType,
        R: DeserializeOwned + Type,
    {
        self.conn
            .call_method(Some(dest), path, Some(iface), method, body)
            .map_err(e)?
            .body()
            .deserialize::<R>()
            .map_err(e)
    }

    fn prop<T>(&self, dest: &str, path: &str, iface: &str, name: &str) -> Result<T, String>
    where
        T: TryFrom<OwnedValue>,
        T::Error: std::fmt::Display,
    {
        let v: OwnedValue = self.call(dest, path, "org.freedesktop.DBus.Properties", "Get", &(iface, name))?;
        T::try_from(v).map_err(e)
    }

    /// Application names for `--private`, with each application's pid.
    pub fn app_names(&mut self) -> Vec<(u32, String)> {
        let mut out = Vec::new();
        for app in self.apps().unwrap_or_default() {
            if let (Some(pid), Some(name)) = (
                self.pid(&app.bus),
                self.prop::<String>(&app.bus, &app.path, ACCESSIBLE, "Name").ok(),
            ) {
                out.push((pid, name));
            }
        }
        out
    }
}

impl Source for DbusSource {
    fn apps(&mut self) -> Result<Vec<ObjRef>, String> {
        let kids: Vec<(String, OwnedObjectPath)> = self.call(REGISTRY, ROOT, ACCESSIBLE, "GetChildren", &())?;
        Ok(kids
            .into_iter()
            .map(|(bus, path)| ObjRef {
                bus,
                path: path.as_str().to_string(),
            })
            .collect())
    }

    fn pid(&mut self, bus: &str) -> Option<u32> {
        self.call(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "GetConnectionUnixProcessID",
            &(bus,),
        )
        .ok()
    }

    fn info(&mut self, o: &ObjRef) -> Result<NodeInfo, String> {
        let (b, p) = (o.bus.as_str(), o.path.as_str());
        let interfaces: Vec<String> = self.call(b, p, ACCESSIBLE, "GetInterfaces", &())?;
        let extents = if interfaces.iter().any(|i| i == COMPONENT) {
            self.call::<_, (i32, i32, i32, i32)>(b, p, COMPONENT, "GetExtents", &(COORD_SCREEN,))
                .ok()
                .map(|(x, y, w, h)| [x, y, w, h])
        } else {
            None
        };
        Ok(NodeInfo {
            role: self.call(b, p, ACCESSIBLE, "GetRole", &())?,
            role_name: self.call(b, p, ACCESSIBLE, "GetRoleName", &())?,
            name: self.prop(b, p, ACCESSIBLE, "Name").unwrap_or_default(),
            description: self.prop(b, p, ACCESSIBLE, "Description").unwrap_or_default(),
            states: self.call(b, p, ACCESSIBLE, "GetState", &())?,
            interfaces,
            extents,
        })
    }

    fn children(&mut self, o: &ObjRef) -> Result<Vec<ObjRef>, String> {
        let kids: Vec<(String, OwnedObjectPath)> = self.call(&o.bus, &o.path, ACCESSIBLE, "GetChildren", &())?;
        Ok(kids
            .into_iter()
            .map(|(bus, path)| ObjRef {
                bus,
                path: path.as_str().to_string(),
            })
            .collect())
    }

    fn text(&mut self, o: &ObjRef, max: i32) -> Option<String> {
        self.call(&o.bus, &o.path, TEXT, "GetText", &(0i32, max)).ok()
    }

    fn do_action(&mut self, o: &ObjRef, preferred: &[&str]) -> Result<(), String> {
        let actions: Vec<(String, String, String)> = self.call(&o.bus, &o.path, ACTION, "GetActions", &())?;
        if actions.is_empty() {
            return Err("bad_command: the element has no action".into());
        }
        // GetActions lists the names in the desktop's language; GetName(i)
        // is the untranslated one that `preferred` holds (#1142).
        let localized: Vec<String> = actions.iter().map(|a| a.0.clone()).collect();
        let untranslated = |i: i32| -> Option<String> { self.call(&o.bus, &o.path, ACTION, "GetName", &(i,)).ok() };
        // Only a known press-like action: the first action of an unknown
        // element could do anything (delete, expand, open a menu).
        let index = press_action_index(actions.len(), &localized, untranslated, preferred)
            .ok_or("bad_command: the element has no press action (click, press, activate, toggle, jump or open)")?;
        let ok: bool = self.call(&o.bus, &o.path, ACTION, "DoAction", &(index,))?;
        if ok {
            Ok(())
        } else {
            Err("bad_command: the action was refused".into())
        }
    }

    fn grab_focus(&mut self, o: &ObjRef) -> Result<(), String> {
        let ok: bool = self.call(&o.bus, &o.path, COMPONENT, "GrabFocus", &())?;
        if ok {
            Ok(())
        } else {
            Err("bad_command: focus was refused".into())
        }
    }

    fn insert_text(&mut self, o: &ObjRef, text: &str) -> Result<(), String> {
        let caret: i32 = self.prop(&o.bus, &o.path, TEXT, "CaretOffset").unwrap_or(-1);
        let position = if caret >= 0 {
            caret
        } else {
            self.prop(&o.bus, &o.path, TEXT, "CharacterCount").unwrap_or(0)
        };
        let length = text.chars().count() as i32;
        let ok: bool = self.call(&o.bus, &o.path, EDITABLE, "InsertText", &(position, text, length))?;
        if ok {
            Ok(())
        } else {
            Err("bad_command: the field refused the text".into())
        }
    }
}

// ------------------------------------------------------------------ keyboard focus

const EVENT_OBJECT: &str = "org.a11y.atspi.Event.Object";
const EVENT_WINDOW: &str = "org.a11y.atspi.Event.Window";

/// What an accessibility event says about the keyboard focus.
#[derive(Debug, PartialEq)]
pub enum FocusEvent {
    Gained(ObjRef),
    /// A window of this app lost it: whatever takes over may never say so.
    Lost(String),
}

/// `member` and the first body fields (`kind`, `detail1`) of an event.
pub fn focus_event(interface: &str, member: &str, kind: &str, on: i32, from: ObjRef) -> Option<FocusEvent> {
    match (interface, member) {
        (EVENT_OBJECT, "StateChanged") if kind == "focused" && on == 1 => Some(FocusEvent::Gained(from)),
        (EVENT_WINDOW, "Deactivate" | "Destroy") => Some(FocusEvent::Lost(from.bus)),
        _ => None,
    }
}

/// Drive on the whole screen: which field has the keyboard, told by the apps
/// as it changes. No app's tree is read, only the role and states of the one
/// object that has focus, and nothing of it is sent or logged.
pub struct FocusWatch {
    source: DbusSource,
    focus: std::sync::Arc<std::sync::Mutex<Option<ObjRef>>>,
}

impl FocusWatch {
    pub fn connect() -> Result<FocusWatch, String> {
        let source = DbusSource::connect()?;
        // Its own connection and one queue for every event, in the order they
        // were sent: a window's loss must not be read before an older focus.
        let watch = DbusSource::connect()?;
        let bus = zbus::blocking::fdo::DBusProxy::new(&watch.conn).map_err(e)?;
        let events = zbus::blocking::MessageIterator::from(&watch.conn);
        for (interface, event) in [
            (EVENT_OBJECT, "object:state-changed:focused"),
            (EVENT_WINDOW, "window:"),
        ] {
            let rule = zbus::MatchRule::builder()
                .msg_type(zbus::message::Type::Signal)
                .interface(interface)
                .map_err(e)?
                .build();
            bus.add_match_rule(rule).map_err(e)?;
            // Apps send only what somebody registered for.
            watch
                .conn
                .call_method(
                    Some(REGISTRY),
                    "/org/a11y/atspi/registry",
                    Some("org.a11y.atspi.Registry"),
                    "RegisterEvent",
                    &(event, Vec::<String>::new(), ""),
                )
                .map_err(e)?;
        }
        let focus = std::sync::Arc::new(std::sync::Mutex::new(None));
        let now = focus.clone();
        std::thread::Builder::new()
            .name("freefall-focus".into())
            .spawn(move || {
                let set = |value| {
                    if let Ok(mut now) = now.lock() {
                        *now = value;
                    }
                };
                let mut last: Option<ObjRef> = None;
                for message in events {
                    let Ok(message) = message else { break };
                    match read_focus(&message) {
                        Some(FocusEvent::Gained(o)) => last = Some(o),
                        // Only its own window's loss: the next window may have
                        // said what it focused already.
                        Some(FocusEvent::Lost(bus)) => last = last.filter(|o| o.bus != bus),
                        None => continue,
                    }
                    set(last.clone());
                }
                // The bus went away: nothing is known any more.
                set(None);
            })
            .map_err(|err| format!("focus thread: {err}"))?;
        Ok(FocusWatch { source, focus })
    }
}

fn read_focus(message: &zbus::Message) -> Option<FocusEvent> {
    let header = message.header();
    let body = message.body();
    let fields: zbus::zvariant::Structure = body.deserialize().ok()?;
    let (Some(Value::Str(kind)), Some(Value::I32(on))) = (fields.fields().first(), fields.fields().get(1)) else {
        return None;
    };
    let from = ObjRef {
        bus: header.sender()?.to_string(),
        path: header.path()?.to_string(),
    };
    focus_event(header.interface()?, header.member()?, kind, *on, from)
}

impl freefall_client_core::backend::Accessibility for FocusWatch {
    fn tree(
        &mut self,
        _: freefall_client_core::privacy::TargetBinding,
        _: [f64; 4],
        _: [u32; 2],
    ) -> Result<Vec<freefall_client_core::privacy::AxNode>, String> {
        Err("Drive on the whole screen reads no app's elements".into())
    }

    fn act(
        &mut self,
        _: freefall_client_core::privacy::TargetBinding,
        _: &freefall_client_core::protocol::AxElement,
        _: &freefall_client_core::backend::AxAction,
    ) -> Result<&'static str, String> {
        Err("no_target_app".into())
    }

    fn focus_may_be_secure(&mut self) -> Result<bool, String> {
        // The click or key just before may still be moving the focus.
        std::thread::sleep(Duration::from_millis(120));
        let focus = self.focus.lock().map_err(|_| "the focus watch failed")?.clone();
        // Many apps never say it (a browser without a screen reader). With
        // confirmations off, only a field known to be a password one asks.
        let Some(o) = focus else {
            return match crate::turned_off("FREEFALL_CONFIRMATIONS") {
                true => Ok(false),
                false => Err("no app said which field has focus".into()),
            };
        };
        let role: u32 = self.source.call(&o.bus, &o.path, ACCESSIBLE, "GetRole", &())?;
        let name: String = self.source.call(&o.bus, &o.path, ACCESSIBLE, "GetRoleName", &())?;
        let states: Vec<u32> = self.source.call(&o.bus, &o.path, ACCESSIBLE, "GetState", &())?;
        Ok(crate::atspi::focus_may_be_secure(role, &name, &states))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn focus_comes_from_focused_events_and_goes_with_the_window() {
        let o = || ObjRef {
            bus: ":1.7".into(),
            path: "/field".into(),
        };
        let read = |i, m, k, on| focus_event(i, m, k, on, o());
        assert_eq!(
            read(EVENT_OBJECT, "StateChanged", "focused", 1),
            Some(FocusEvent::Gained(o()))
        );
        assert_eq!(
            read(EVENT_OBJECT, "StateChanged", "focused", 0),
            None,
            "the next one says where it went"
        );
        assert_eq!(read(EVENT_OBJECT, "StateChanged", "showing", 1), None);
        assert_eq!(
            read(EVENT_WINDOW, "Deactivate", "", 0),
            Some(FocusEvent::Lost(":1.7".into()))
        );
        assert_eq!(read(EVENT_WINDOW, "Activate", "", 0), None);
    }
}
