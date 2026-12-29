//! Protocol 4 requests that can be handed straight to a service. Keep the
//! dispatch mode and argument order next to the wire name. The handler is
//! always a static target, never an attribute supplied by a client.
use Argument::{Flag, Value};
use Delivery::{Inline, Task};
use Payload::{Fields, Message};

#[derive(Debug, PartialEq)]
pub enum Argument {
    Value(&'static str),
    Flag(&'static str), // only JSON true enables an option
}
#[derive(Debug, PartialEq)]
pub enum Payload {
    Message,
    Fields(&'static [Argument]),
}
#[derive(Debug, PartialEq)]
pub enum Delivery {
    Inline,
    Task,
}

#[derive(Debug, PartialEq)]
pub struct Route {
    pub handler: &'static str,
    pub delivery: Delivery,
    pub payload: Payload,
}

macro_rules! routes {
    ($($kind:literal => $delivery:ident $handler:ident $payload:expr;)+) => {
        pub fn route(kind: &str) -> Option<Route> {
            match kind {
                $($kind => Some(Route { handler: stringify!($handler), delivery:$delivery, payload:$payload }),)+
                _ => None,
            }
        }
        #[cfg(test)]
        const KINDS:&[&str]=&[$($kind,)+];
    }
}

routes! {
    "prepare_anchor" => Task prepare_anchor Message;
    "prepare_terrain" => Task prepare_terrain Message;
    "commit_anchor" => Inline commit_anchor Fields(&[Value("anchorId")]);
    "commit_terrain" => Inline commit_terrain Message;
    "terrain_patch" => Task terrain_patch Message;
    "far_missing" => Inline far_missing Message;
    "server_list" => Task server_list Fields(&[]);
    "map_tiles" => Task map_tiles Message;
    "geocode" => Task geocode Message;
    "air_traffic" => Task air_traffic Message;
    "debug_map" => Task debug_map Message;
    "bus_lines" => Task bus_lines Message;
    "cache_map" => Task cache_map Message;
    "area_plan" => Task area_plan Message;
    "area_add" => Task area_add Message;
    "area_cmd" => Task area_cmd Message;
    "preload_place" => Inline preload_place Message;
    "stations" => Task stations Message;
    "plants" => Task plants_query Message;
    "map_extras" => Task map_extras Message;
    "route" => Task route Message;
    "where" => Task where Message;
    "map_labels" => Task map_labels Message;
    "places" => Task places Message;
    "towns" => Task towns Message;
    "place_details" => Task place_details Message;
    "place_photos" => Task place_photos Message;
    "ground" => Task ground Message;
    "map_focus" => Inline on_map_focus Message;
    "random_place" => Task random_place Message;
    "place_previews" => Task place_previews Message;
    "globe_req" => Task globe Message;
    "space_clouds_req" => Task space_clouds Message;
    "update_now" => Task update_now Fields(&[Value("version")]);
    "addons_list" => Task addons_list Fields(&[Flag("refresh")]);
    "addon_detail" => Task addon_detail Fields(&[Value("id"), Flag("refresh")]);
    "addon_install" => Task addon_install Fields(&[Value("id"), Flag("consent"), Flag("mp"), Value("offer")]);
    "addon_add" => Task addon_add Fields(&[Value("repo")]);
    "addon_options" => Task addon_options Fields(&[Value("id"), Value("values")]);
    "addon_forget" => Task addon_forget Fields(&[Value("id")]);
    "addon_run" => Task addon_run Fields(&[Value("id"), Value("op")]);
    "addon_applied" => Task addon_applied Fields(&[Value("id"), Value("op"), Flag("ok"), Value("error")]);
    "cache" => Inline on_cache Message;
    "app_path" => Task app_path Message;
    "report_context" => Task report_context Message;
    "report_saved" => Task report_saved Message;
    "graphics" => Inline set_graphics Message;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fields_follow_the_protocol_table() {
        let table: serde_json::Value =
            serde_json::from_str(include_str!("../../../../../server/protocol_table.json"))
                .unwrap();
        let messages = &table["mod_to_server"];
        assert_eq!(KINDS.len(), 47);
        for &kind in KINDS {
            let fields = &messages[kind]["fields"];
            assert!(fields.is_object(), "{kind}");
            if let Fields(args) = route(kind).unwrap().payload {
                for arg in args {
                    let (Flag(k) | Value(k)) = arg;
                    assert!(fields[*k].is_object(), "{kind}.{k}");
                    if matches!(arg, Flag(_)) {
                        assert_eq!(fields[*k]["type"], "bool", "{kind}.{k}");
                    }
                }
            }
        }
    }

    /// addon_install's handler takes every field of the table: a lost `offer` (the SHA-256 of the file the player
    /// approved) switches its check off without an error.
    #[test]
    fn an_install_passes_every_field_of_the_table() {
        let table: serde_json::Value =
            serde_json::from_str(include_str!("../../../../../server/protocol_table.json"))
                .unwrap();
        let install = route("addon_install").unwrap();
        assert_eq!(
            install.payload,
            Fields(&[Value("id"), Flag("consent"), Flag("mp"), Value("offer")])
        );
        let Fields(args) = install.payload else {
            unreachable!()
        };
        let mut passed: Vec<&str> = args.iter().map(|(Flag(k) | Value(k))| *k).collect();
        passed.sort_unstable();
        let mut fields: Vec<&str> = table["mod_to_server"]["addon_install"]["fields"]
            .as_object()
            .unwrap()
            .keys()
            .map(String::as_str)
            .collect();
        fields.sort_unstable();
        assert_eq!(passed, fields);
    }

    #[test]
    fn unknown_handlers_are_never_selected_by_name() {
        for name in [
            "",
            "spawn",
            "set_graphics",
            "plants_query",
            "addon_run\0",
            "on_cache",
            "pose",
            "hello",
        ] {
            assert_eq!(route(name), None);
        }
        assert_eq!(route("commit_anchor").unwrap().delivery, Inline);
        assert_eq!(route("prepare_anchor").unwrap().delivery, Task);
    }
}
