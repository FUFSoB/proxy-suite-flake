# services.proxy-suite.tui

The `proxy-tui` terminal UI.

Part of the [proxy-suite options reference](./index.md).

## Options

- tui
  - [enable](#services-proxy-suite-tui-enable)
  - [hideTabs](#services-proxy-suite-tui-hidetabs)
  - [tabs](#services-proxy-suite-tui-tabs)
    - `<name>`
      - [actions](#services-proxy-suite-tui-tabs-name-actions)
        - item
          - [argv](#services-proxy-suite-tui-tabs-name-actions-argv)
          - [confirm](#services-proxy-suite-tui-tabs-name-actions-confirm)
          - [fields](#services-proxy-suite-tui-tabs-name-actions-fields)
            - item
              - [choices](#services-proxy-suite-tui-tabs-name-actions-fields-choices)
              - [fixed](#services-proxy-suite-tui-tabs-name-actions-fields-fixed)
              - [hint](#services-proxy-suite-tui-tabs-name-actions-fields-hint)
              - [items](#services-proxy-suite-tui-tabs-name-actions-fields-items)
              - [label](#services-proxy-suite-tui-tabs-name-actions-fields-label)
              - [name](#services-proxy-suite-tui-tabs-name-actions-fields-name)
              - [optional](#services-proxy-suite-tui-tabs-name-actions-fields-optional)
              - [secret](#services-proxy-suite-tui-tabs-name-actions-fields-secret)
          - [key](#services-proxy-suite-tui-tabs-name-actions-key)
          - [label](#services-proxy-suite-tui-tabs-name-actions-label)
          - [mode](#services-proxy-suite-tui-tabs-name-actions-mode)
          - [row](#services-proxy-suite-tui-tabs-name-actions-row)
          - [stdin](#services-proxy-suite-tui-tabs-name-actions-stdin)
          - [tty](#services-proxy-suite-tui-tabs-name-actions-tty)
          - [when](#services-proxy-suite-tui-tabs-name-actions-when)
      - [columns](#services-proxy-suite-tui-tabs-name-columns)
      - [id](#services-proxy-suite-tui-tabs-name-id)
      - [order](#services-proxy-suite-tui-tabs-name-order)
      - [rows](#services-proxy-suite-tui-tabs-name-rows)
      - [summary](#services-proxy-suite-tui-tabs-name-summary)
      - [title](#services-proxy-suite-tui-tabs-name-title)

<a id="services-proxy-suite-tui-enable"></a>
## services\.proxy-suite\.tui\.enable

Whether to enable proxy-tui, a terminal UI\.

**Type:** boolean\
**Default:** `true`

<a id="services-proxy-suite-tui-hidetabs"></a>
## services\.proxy-suite\.tui\.hideTabs

Tab ids, built-in or declared, left out of the tab bar\.

**Type:** list of string\
**Default:** `[ ]`\
**Example:** `[ "inbound-users" ]`

<a id="services-proxy-suite-tui-tabs"></a>
## services\.proxy-suite\.tui\.tabs

Tabs of your own, in proxy-tui and the GUI alike: rows from a command, actions that run
commands\. Each becomes ` tabs/<id>.json ` in the directory the front ends read first; a user’s
` ~/.config/proxy-suite/tui/tabs/*.json ` (same format) come after and win by id\. Commands run
as the user and are never elevated: one that needs root asks for it itself\.

**Type:** attribute set of (open submodule of attribute set of anything)\
**Default:** `{ }`\
**Example:**

```nix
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

```

<a id="services-proxy-suite-tui-tabs-name-actions"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions

What its keys do\.

**Type:** list of (open submodule of attribute set of anything)\
**Default:** `[ ]`

<a id="services-proxy-suite-tui-tabs-name-actions-argv"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.argv

The command, run as the user without a shell and without proxy-ctl\. ` {row.<column>} ` and
` {field.<name>} ` are filled in within the one argument they appear in\.

**Type:** non-empty (list of string)\
**Example:** `[ "corp-vpn" "up" "--stdin" ]`

<a id="services-proxy-suite-tui-tabs-name-actions-confirm"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.confirm

Ask first, showing the command line\.

**Type:** boolean\
**Default:** `false`

<a id="services-proxy-suite-tui-tabs-name-actions-fields"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.fields

A form asks for these first\.

**Type:** list of (open submodule of attribute set of anything)\
**Default:** `[ ]`

<a id="services-proxy-suite-tui-tabs-name-actions-fields-choices"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.fields\.\*\.choices

Values offered while typing\.

**Type:** list of string\
**Default:** `[ ]`

<a id="services-proxy-suite-tui-tabs-name-actions-fields-fixed"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.fields\.\*\.fixed

Only ` choices ` go: picked from a list\.

**Type:** boolean\
**Default:** `false`

<a id="services-proxy-suite-tui-tabs-name-actions-fields-hint"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.fields\.\*\.hint

What it takes, or an example after ` e.g.  `\.

**Type:** string\
**Default:** `""`

<a id="services-proxy-suite-tui-tabs-name-actions-fields-items"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.fields\.\*\.items

A list; an argument that is only ` {field.<name>} ` becomes one argument per value\.

**Type:** boolean\
**Default:** `false`

<a id="services-proxy-suite-tui-tabs-name-actions-fields-label"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.fields\.\*\.label

Shown beside the box; the name when unset\.

**Type:** null or string\
**Default:** `null`

<a id="services-proxy-suite-tui-tabs-name-actions-fields-name"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.fields\.\*\.name

Its key in ` {field.<name>} ` placeholders\.

**Type:** string

<a id="services-proxy-suite-tui-tabs-name-actions-fields-optional"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.fields\.\*\.optional

The form runs with it empty\.

**Type:** boolean\
**Default:** `false`

<a id="services-proxy-suite-tui-tabs-name-actions-fields-secret"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.fields\.\*\.secret

Typed masked, never remembered, shown as ` <secret> ` in every command line\. It may only
appear in ` stdin `: a tab that puts it in ` argv ` is rejected when it loads\.

**Type:** boolean\
**Default:** `false`

<a id="services-proxy-suite-tui-tabs-name-actions-key"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.key

Its key in the TUI (` ctrl+r `, ` N ` for shift+n)\.

**Type:** string\
**Example:** `"u"`

<a id="services-proxy-suite-tui-tabs-name-actions-label"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.label

What it does, as the key list and the GUI’s menu show it\.

**Type:** string

<a id="services-proxy-suite-tui-tabs-name-actions-mode"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.mode

run: its last line in the feedback bar; dialog: output streamed into a dialog; suspend:
the terminal handed over (TUI only); pause: the same, then wait for enter; copy: its last
line to the clipboard\.

**Type:** one of “run”, “dialog”, “suspend”, “pause”, “copy”\
**Default:** `"run"`

<a id="services-proxy-suite-tui-tabs-name-actions-row"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.row

Without ` when `: offered on any selected row, but not with none\.

**Type:** boolean\
**Default:** `false`

<a id="services-proxy-suite-tui-tabs-name-actions-stdin"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.stdin

Text the command reads, with the same placeholders\. Where secret fields go\.

**Type:** null or string\
**Default:** `null`\
**Example:**

```nix
''
  {field.password}
''
```

<a id="services-proxy-suite-tui-tabs-name-actions-tty"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.tty

It asks on the terminal: only the TUI offers it\. Implied by suspend and pause\.

**Type:** boolean\
**Default:** `false`

<a id="services-proxy-suite-tui-tabs-name-actions-when"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.actions\.\*\.when

Offered only on a selected row whose fields have these values (one of a list)\. Unset: a
tab-wide action, offered with any row or none (see ` row `)\.

**Type:** null or (attribute set of (string or list of string))\
**Default:** `null`\
**Example:** `{ kind = "corp"; state = "down"; }`

<a id="services-proxy-suite-tui-tabs-name-columns"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.columns

` [row field, heading] ` per column\.

**Type:** non-empty (list of list of string)\
**Example:** `[ [ "name" "Name" ] [ "state" "State" ] ]`

<a id="services-proxy-suite-tui-tabs-name-id"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.id

Its id; a built-in tab’s replaces that tab\.

**Type:** string matching the pattern \[a-z]\[a-z0-9_-]\*\
**Default:** `"‹name›"`

<a id="services-proxy-suite-tui-tabs-name-order"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.order

Its place: built-in tabs sit at 0, 10, 20… in their usual order\.

**Type:** signed integer\
**Default:** `1000`

<a id="services-proxy-suite-tui-tabs-name-rows"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.rows

Prints the rows: a JSON list of objects, each with a unique ` key ` (else its index)\.
Run at every refresh, as the user, with a 15 s limit; a failure shows in the tab\.

**Type:** non-empty (list of string)

<a id="services-proxy-suite-tui-tabs-name-summary"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.summary

Prints the text above the table\.

**Type:** null or (non-empty (list of string))\
**Default:** `null`

<a id="services-proxy-suite-tui-tabs-name-title"></a>
## services\.proxy-suite\.tui\.tabs\.\<name>\.title

Its name in the tab bar\.

**Type:** string\
**Default:** `"‹name›"`
