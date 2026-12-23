//! Questions to the user in a window (zenity), not in a terminal: the yes to
//! Drive before anything is shared, and each `confirm.request`.
//!
//! No answer is a no: a closed or timed out window, a missing zenity, a
//! stopped run. The No button is the default one. The session posts no input
//! while a question is open, so the agent cannot press Allow itself.

use std::process::{Child, Command, Stdio};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::channel;
use std::time::{Duration, Instant};

use freefall_client_core::session::Question;

/// How long a question stays open: the brain waits this long for the answer.
pub const ASK: Duration = Duration::from_secs(58);
const POLL: Duration = Duration::from_millis(50);
/// The window is still fading out over what it asked about when zenity ends.
const FADE: Duration = Duration::from_millis(350);

/// The words, in Portuguese or English by the desktop's language.
pub struct Words {
    pub drive: &'static str,
    pub action: &'static str,
    pub yes: &'static str,
    pub no: &'static str,
}

pub fn words(lang: &str) -> Words {
    if lang.starts_with("pt") {
        Words {
            drive: "Deixar o agente ver a tela inteira e usar o mouse e o teclado deste computador?\n\n\
                    Ele alcança qualquer janela aberta. Feche antes o que ele não deve ver ou tocar.\n\
                    Para parar: o ícone do Freefall na barra de cima.",
            action: "O agente quer fazer isto no seu computador:",
            yes: "Permitir",
            no: "Não permitir",
        }
    } else {
        Words {
            drive: "Let the agent see the whole screen and use this computer's mouse and keyboard?\n\n\
                    It reaches every open window. First close what it must not see or touch.\n\
                    To stop it: run `freefall stop`.",
            action: "The agent wants to do this on your computer:",
            yes: "Allow",
            no: "Do not allow",
        }
    }
}

fn lang() -> String {
    ["LC_ALL", "LC_MESSAGES", "LANG"]
        .iter()
        .filter_map(|k| std::env::var(k).ok())
        .find(|v| !v.is_empty())
        .unwrap_or_default()
}

/// What the question says. Control characters are shown as spaces, and a long
/// action is cut with a mark, so it cannot push the buttons off the screen.
pub fn action_text(intro: &str, summary: &str) -> String {
    const MOST: usize = 600;
    let clean: String = summary.chars().map(|c| if c.is_control() { ' ' } else { c }).collect();
    let cut: String = clean.chars().take(MOST).collect();
    let more = if clean.chars().count() > MOST { " […]" } else { "" };
    format!("{intro}\n\n{cut}{more}")
}

fn open(text: &str, w: &Words) -> std::io::Result<Child> {
    Command::new("zenity")
        .args([
            "--question",
            "--no-markup",
            "--default-cancel",
            "--title=Freefall",
            "--width=520",
        ])
        .arg(format!("--ok-label={}", w.yes))
        .arg(format!("--cancel-label={}", w.no))
        .arg(format!("--text={text}"))
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
}

/// Wait for the window's answer; only exit code 0 (the yes button) is a yes.
fn wait(mut child: Child, limit: Duration, cancelled: &AtomicBool) -> bool {
    let end = Instant::now() + limit;
    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                if status.success() {
                    std::thread::sleep(FADE);
                }
                return status.success() && !cancelled.load(Ordering::SeqCst);
            }
            Ok(None) if Instant::now() < end && !cancelled.load(Ordering::SeqCst) => std::thread::sleep(POLL),
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return false;
            }
        }
    }
}

/// Ask about one action; returns at once (`session::ConfirmHandler`).
pub fn confirm(summary: &str) -> Question {
    let w = words(&lang());
    ask(open(&action_text(w.action, summary), &w), ASK)
}

fn ask(child: std::io::Result<Child>, limit: Duration) -> Question {
    let (tx, answer) = channel();
    let cancelled = Arc::new(AtomicBool::new(false));
    let seen = cancelled.clone();
    match child {
        // The sender goes away with the thread: no thread, no answer, a no.
        Ok(child) => drop(
            std::thread::Builder::new()
                .name("freefall-question".into())
                .spawn(move || {
                    let _ = tx.send(wait(child, limit, &seen));
                }),
        ),
        Err(err) => eprintln!("the question could not be shown (zenity): {err}"),
    }
    Question { answer, cancelled }
}

/// The yes to Drive. It is asked on every run and no flag answers it.
pub fn allow_drive() -> Result<(), String> {
    let w = words(&lang());
    let child = open(w.drive, &w)
        .map_err(|err| format!("drive mode asks you in a window, and zenity could not open one: {err}"))?;
    if wait(child, ASK, &AtomicBool::new(false)) {
        Ok(())
    } else {
        Err("drive mode was not allowed, so nothing is shared".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(script: &str) -> std::io::Result<Child> {
        Command::new("sh").args(["-c", script]).spawn()
    }

    #[test]
    fn only_the_yes_button_is_a_yes() {
        let long = Duration::from_secs(10);
        assert!(ask(run("exit 0"), long).answer.recv().unwrap());
        assert!(
            !ask(run("exit 1"), long).answer.recv().unwrap(),
            "no, or the window was closed"
        );
        assert!(
            !ask(run("kill -9 $$"), long).answer.recv().unwrap(),
            "the window was killed"
        );
        assert!(
            !ask(run("sleep 30"), Duration::from_millis(80)).answer.recv().unwrap(),
            "no answer"
        );
        let missing = Command::new("/nonexistent/zenity").spawn();
        assert!(ask(missing, long).answer.recv().is_err(), "no window: no answer at all");
    }

    #[test]
    fn a_dropped_question_closes_its_window() {
        let q = ask(run("sleep 30"), Duration::from_secs(20));
        let start = Instant::now();
        q.cancelled.store(true, Ordering::SeqCst);
        assert!(!q.answer.recv().unwrap());
        assert!(start.elapsed() < Duration::from_secs(5));
    }

    #[test]
    fn a_long_or_multiline_action_cannot_reshape_the_question() {
        let text = action_text("intro", &format!("click\n\n{}", "x".repeat(900)));
        assert_eq!(text.matches('\n').count(), 2, "only the line break after the intro");
        assert!(text.ends_with(" […]") && text.chars().count() < 640);
        assert_eq!(words("pt_BR.UTF-8").yes, "Permitir");
        assert_eq!(words("C").yes, "Allow");
    }
}
