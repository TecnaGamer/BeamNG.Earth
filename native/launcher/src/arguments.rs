//! Assemble the native game command without interpreting, removing or
//! reordering any player-supplied token. No shell quoting or path decoding.
pub struct Native<T> {
    pub runtime: Option<T>,
    pub program: T,
    pub shader_flag: T,
    pub user: Option<T>,
}

impl<T> Native<T> {
    /// A direct launch uses gameinstall's existing direct argument policy
    /// on the merged options. Steam uses its own user directory instead.
    pub fn assemble<E>(
        self,
        wrapper: impl IntoIterator<Item = Result<T, E>>,
        extra: impl IntoIterator<Item = Result<T, E>>,
        steam: impl IntoIterator<Item = Result<T, E>>,
        literal: impl Fn(&'static str) -> T,
        direct: Option<impl FnOnce(Vec<T>) -> Result<Vec<T>, E>>,
    ) -> Result<Vec<T>, E> {
        let wrapper = wrapper.into_iter();
        let options = extra.into_iter().chain(steam);
        // Keep a small starting allocation for unsized iterators, without
        // trusting arbitrary length hints to request unbounded allocations.
        let count = wrapper.size_hint().0.min(64)
            + options.size_hint().0.min(64)
            + 2
            + 3 * usize::from(self.runtime.is_some())
            + 2 * usize::from(self.user.is_some());
        let mut out = Vec::with_capacity(count.max(8));
        for token in wrapper {
            out.push(token?);
        }
        if let Some(runtime) = self.runtime {
            out.extend([runtime, literal("--verb=waitforexitandrun"), literal("--")]);
        }
        out.extend([self.program, self.shader_flag]);
        if let Some(apply) = direct {
            out.extend(apply(options.collect::<Result<_, _>>()?)?);
        } else {
            if let Some(user) = self.user {
                out.extend([literal("-userpath"), user]);
            }
            for token in options {
                out.push(token?);
            }
        }
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const FLAG: &str = "-noLoadShaderCache";
    type Args = Vec<&'static str>;
    fn command() -> Native<&'static str> {
        Native {
            runtime: Some("/rt"),
            program: "/game",
            shader_flag: FLAG,
            user: Some("/u"),
        }
    }
    fn words(input: Args) -> impl Iterator<Item = Result<&'static str, ()>> {
        input.into_iter().map(Ok)
    }
    fn steam() -> Option<fn(Args) -> Result<Args, ()>> {
        None
    }

    #[test]
    fn wrapper_runtime_and_options_are_in_order() {
        let argv = command()
            .assemble(
                words(vec!["wrap", FLAG]),
                words(vec!["-gfx", "vk"]),
                words(vec!["-luafile", FLAG, ""]),
                |s| s,
                steam(),
            )
            .unwrap();
        assert_eq!(
            argv,
            [
                "wrap",
                FLAG,
                "/rt",
                "--verb=waitforexitandrun",
                "--",
                "/game",
                FLAG,
                "-userpath",
                "/u",
                "-gfx",
                "vk",
                "-luafile",
                FLAG,
                ""
            ]
        );
    }

    #[test]
    fn direct_policy_gets_the_whole_option_list_once() {
        let cmd = Native {
            runtime: None,
            ..command()
        };
        let argv = cmd
            .assemble(
                words(vec!["wrapper"]),
                words(vec!["value 1"]),
                words(vec!["🚗", FLAG]),
                |s| s,
                Some(|mut options: Args| {
                    assert_eq!(options, ["value 1", "🚗", FLAG]);
                    options.insert(0, "-nosteam");
                    Ok(options)
                }),
            )
            .unwrap();
        assert_eq!(
            argv,
            ["wrapper", "/game", FLAG, "-nosteam", "value 1", "🚗", FLAG]
        );
    }

    #[test]
    fn plain_argv_with_no_user_or_runtime() {
        let cmd = Native {
            runtime: None,
            user: None,
            ..command()
        };
        let argv = cmd.assemble([], [], [], |s| s, steam()).unwrap();
        assert_eq!(argv, ["/game", FLAG]);
    }

    #[test]
    fn failures_do_not_return_partial_commands() {
        assert_eq!(
            command().assemble([], [], [Err(())], |s| s, Some(|_| panic!())),
            Err(())
        );
        assert_eq!(
            command().assemble([], [], [], |s| s, Some(|_| Err(42))),
            Err(42)
        );
    }
}
