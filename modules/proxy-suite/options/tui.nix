{ lib, ... }:

let
  inherit (lib) mkOption types;
  json = (lib.types.attrsOf lib.types.anything);
  argv = types.nonEmptyListOf types.str;

  field = types.submodule {
    freeformType = json;
    options = {
      name = mkOption {
        type = types.str;
        description = "Its key in `{field.<name>}` placeholders.";
      };
      label = mkOption {
        type = types.nullOr types.str;
        default = null;
        description = "Shown beside the box; the name when unset.";
      };
      hint = mkOption {
        type = types.str;
        default = "";
        description = "What it takes, or an example after `e.g. `.";
      };
      optional = mkOption {
        type = types.bool;
        default = false;
        description = "The form runs with it empty.";
      };
      secret = mkOption {
        type = types.bool;
        default = false;
        description = ''
          Typed masked, never remembered, shown as `<secret>` in every command line. It may only
          appear in `stdin`: a tab that puts it in `argv` is rejected when it loads.
        '';
      };
      choices = mkOption {
        type = types.listOf types.str;
        default = [ ];
        description = "Values offered while typing.";
      };
      fixed = mkOption {
        type = types.bool;
        default = false;
        description = "Only `choices` go: picked from a list.";
      };
      items = mkOption {
        type = types.bool;
        default = false;
        description = "A list; an argument that is only `{field.<name>}` becomes one argument per value.";
      };
    };
  };

  action = types.submodule {
    freeformType = json;
    options = {
      key = mkOption {
        type = types.str;
        example = "u";
        description = "Its key in the TUI (`ctrl+r`, `N` for shift+n).";
      };
      label = mkOption {
        type = types.str;
        description = "What it does, as the key list and the GUI's menu show it.";
      };
      argv = mkOption {
        type = argv;
        example = [
          "corp-vpn"
          "up"
          "--stdin"
        ];
        description = ''
          The command, run as the user without a shell and without proxy-ctl. `{row.<column>}` and
          `{field.<name>}` are filled in within the one argument they appear in.
        '';
      };
      stdin = mkOption {
        type = types.nullOr types.str;
        default = null;
        example = "{field.password}\n";
        description = "Text the command reads, with the same placeholders. Where secret fields go.";
      };
      fields = mkOption {
        type = types.listOf field;
        default = [ ];
        description = "A form asks for these first.";
      };
      when = mkOption {
        type = types.nullOr (types.attrsOf (types.either types.str (types.listOf types.str)));
        default = null;
        example = {
          kind = "corp";
          state = "down";
        };
        description = ''
          Offered only on a selected row whose fields have these values (one of a list). Unset: a
          tab-wide action, offered with any row or none (see `row`).
        '';
      };
      row = mkOption {
        type = types.bool;
        default = false;
        description = "Without `when`: offered on any selected row, but not with none.";
      };
      confirm = mkOption {
        type = types.bool;
        default = false;
        description = "Ask first, showing the command line.";
      };
      mode = mkOption {
        type = types.enum [
          "run"
          "dialog"
          "suspend"
          "pause"
          "copy"
        ];
        default = "run";
        description = ''
          run: its last line in the feedback bar; dialog: output streamed into a dialog; suspend:
          the terminal handed over (TUI only); pause: the same, then wait for enter; copy: its last
          line to the clipboard.
        '';
      };
      tty = mkOption {
        type = types.bool;
        default = false;
        description = "It asks on the terminal: only the TUI offers it. Implied by suspend and pause.";
      };
    };
  };

  tab = types.submodule (
    { name, ... }:
    {
      freeformType = json;
      options = {
        id = mkOption {
          type = types.strMatching "[a-z][a-z0-9_-]*";
          default = name;
          description = "Its id; a built-in tab's replaces that tab.";
        };
        title = mkOption {
          type = types.str;
          default = name;
          description = "Its name in the tab bar.";
        };
        order = mkOption {
          type = types.int;
          default = 1000;
          description = "Its place: built-in tabs sit at 0, 10, 20… in their usual order.";
        };
        columns = mkOption {
          type = types.nonEmptyListOf (types.listOf types.str);
          example = [
            [
              "name"
              "Name"
            ]
            [
              "state"
              "State"
            ]
          ];
          description = "`[row field, heading]` per column.";
        };
        rows = mkOption {
          type = argv;
          description = ''
            Prints the rows: a JSON list of objects, each with a unique `key` (else its index).
            Run at every refresh, as the user, with a 15 s limit; a failure shows in the tab.
          '';
        };
        summary = mkOption {
          type = types.nullOr argv;
          default = null;
          description = "Prints the text above the table.";
        };
        actions = mkOption {
          type = types.listOf action;
          default = [ ];
          description = "What its keys do.";
        };
      };
    }
  );
in
{
  options.services.proxy-suite.tui = {
    enable = lib.mkEnableOption "proxy-tui, a terminal UI" // {
      default = true;
    };

    tabs = mkOption {
      type = types.attrsOf tab;
      default = { };
      example = lib.literalExpression ''
        {
          wifi = {
            title = "Wi-Fi";
            columns = [ [ "ssid" "SSID" ] [ "signal" "Signal" ] ];
            rows = [ "wifi-rows" ];
            actions = [
              { key = "enter"; label = "connect"; row = true; argv = [ "nmcli" "device" "wifi" "connect" "{row.ssid}" ]; }
            ];
          };
        }
      '';
      description = ''
        Tabs of your own, in proxy-tui and the GUI alike: rows from a command, actions that run
        commands. Each becomes `tabs/<id>.json` in the directory the front ends read first; a user's
        `~/.config/proxy-suite/tui/tabs/*.json` (same format) come after and win by id. Commands run
        as the user and are never elevated: one that needs root asks for it itself.
      '';
    };

    hideTabs = mkOption {
      type = types.listOf types.str;
      default = [ ];
      example = [ "inbound-users" ];
      description = "Tab ids, built-in or declared, left out of the tab bar.";
    };
  };
}
