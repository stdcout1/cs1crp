using System;
using System.IO;
using Colossal.Logging;
using Colossal.Serialization.Entities;
using Game;
using Game.SceneFlow;
using Game.Serialization;
using Unity.Entities;

namespace Cs1crpTestCity
{
    /// <summary>
    /// The one question every mutating system here must answer before it touches a city:
    /// <b>is the save that is loaded right now the pinned test city, and was this session
    /// armed for it?</b>
    ///
    /// WHY A FRESH ARM FILE IS NOT ENOUGH (measured)
    /// The arm file is written by <c>tools/testcity.py</c> immediately before it launches
    /// the game, and it is judged by wall-clock age. That is a claim about a *launch*, not
    /// about a *world*. It goes wrong in exactly the case this project keeps hitting: the
    /// launch does not reach the pinned save. Then the operator — or a lane — opens a city
    /// by hand, the arm file is still inside its 15-minute window, and every system that
    /// trusts the file alone edits somebody else's 40 MB save. The arm is a request; the
    /// loaded world is the fact, so both are checked.
    ///
    /// WHY THE CONTENT IS CHECKED TOO
    /// An arm file with the right name and the wrong content is a file this tool did not
    /// write: an older revision left an empty file, a hand copy, a partial write. The
    /// Python side writes the pinned GUID as the file's content (<c>Control.arm</c> and
    /// <c>tools/testcity.py arm()</c>), so the content is the binding that a hand-made
    /// file cannot accidentally satisfy.
    ///
    /// `LoadGameSystem.context.instigatorGuid` is the same field
    /// <c>MapPanelSystem</c> reads back (<c>MapPanelSystem.cs:584</c>), set by
    /// <c>GameManager.Load</c> (<c>GameManager.cs:1159</c>) to the asset the session was
    /// started from. That is the *provider's* answer, not an inference from a filename,
    /// which is the whole point: `-startGame=` addresses the asset by GUID, and the GUID in
    /// the live context is what it resolved to.
    /// </summary>
    internal static class PinnedCity
    {
        /// <summary>
        /// <c>SaveGameMetadata</c> GUID of `CS1CRP Test City`.
        ///
        /// Mirrored by `PINNED_GUIDS["SaveGameMetadata"]` in `tools/testcity.py`; nothing in
        /// either language links them, so `tests/test_testcity_session.py` reads this file
        /// and compares the two strings.
        /// </summary>
        internal const string kSaveGuid = "c51c00000000000000000000000000a1";

        /// <summary>
        /// How long an arm file stays valid, and how far into the future its timestamp may
        /// sit. A file dated in the future is not "very fresh", it is a clock the tool did
        /// not write -- an arm from a machine with a wrong clock must not become a licence.
        /// Mirrored by `ARM_LIFETIME_SECONDS` in `tools/testcity.py`.
        /// </summary>
        internal static readonly TimeSpan kArmLifetime = TimeSpan.FromMinutes(15);
        internal static readonly TimeSpan kClockSkew = TimeSpan.FromSeconds(60);

        private static string s_LastRefusal = "not checked yet";

        /// <summary>The reason the most recent check refused, for the caller's log line.</summary>
        internal static string LastRefusal => s_LastRefusal ?? "unknown";

        /// <summary>32 lowercase hex characters, or null if the text is not a GUID.</summary>
        internal static string NormaliseGuid(string text)
        {
            if (text == null) return null;
            var s = text.Trim().Trim('{', '}').Replace("-", "").ToLowerInvariant();
            if (s.Length != 32) return null;
            foreach (var c in s)
                if (!Uri.IsHexDigit(c)) return null;
            return s;
        }

        /// <summary>
        /// Is the pinned save the one currently loaded?
        ///
        /// Every failure mode reads as false: no default world (a menu), still loading, a
        /// context that is not a `LoadGame` purpose (a new game autoloading a map, the main
        /// menu's cleanup), or a GUID that is not the pinned one. A gate that cannot decide
        /// must fail closed, so nothing here "warns and continues".
        /// </summary>
        internal static bool IsLive(out string why)
        {
            why = null;
            var manager = GameManager.instance;
            if (manager == null) { why = "no GameManager"; return false; }
            if (manager.gameMode != GameMode.Game)
            {
                why = $"game mode is {manager.gameMode}, not Game";
                return false;
            }
            if (manager.isGameLoading) { why = "the game is still loading"; return false; }

            var world = World.DefaultGameObjectInjectionWorld;
            if (world == null || !world.IsCreated) { why = "no default world"; return false; }

            LoadGameSystem loader;
            try { loader = world.GetExistingSystemManaged<LoadGameSystem>(); }
            catch (Exception e)
            {
                why = "LoadGameSystem is unreadable: " + e.GetBaseException().Message;
                return false;
            }
            if (loader == null) { why = "no LoadGameSystem in this world"; return false; }

            try
            {
                var context = loader.context;

                // WHY LoadGame IS NOT THE ONLY ACCEPTABLE PURPOSE (measured in the
                // engine's own code, not guessed)
                // `SerializerSystem` runs the deserialize at
                // `SystemUpdatePhase.Deserialize`, and when the save carries no
                // `FormatTags` it *rewrites* the context before publishing it:
                //   `SerializerSystem.cs:139-152`
                //   `Purpose.LoadGame => Purpose.NewGame, Purpose.LoadMap => Purpose.NewMap`
                //   then `m_LoadGameSystem.context = context;` at `:154`.
                // So for such a save `loader.context.purpose` reads `NewGame` in every
                // world *after* the load has finished, even though `GameManager.Load`
                // was called with `Purpose.LoadGame` (`GameManager.cs:1302`) and the log
                // line said so. Testing `== Purpose.LoadGame` here would therefore make
                // this gate refuse forever on exactly the save it is meant to allow --
                // a fail-closed gate that never opens, which is a broken gate, not a safe
                // one, because the lane's symptom is "the builder silently stopped" and
                // the cause is 200 lines of engine detail away.
                //
                // The identity claim does not rest on the purpose. It rests on the GUID:
                // a new game from a map carries the *map* asset's GUID, a main-menu
                // cleanup carries none, and only a load of the pinned `.cok` carries
                // `kSaveGuid`. The purpose check stays because it rules out the cheap
                // cases early -- `LoadMap`/`SaveGame`/`Cleanup` are never this -- and
                // `NewGame`/`NewMap` are admitted only as the rewrite above, which is
                // recorded in the log line so a wrong admission is still auditable.
                if (context.purpose != Purpose.LoadGame
                    && context.purpose != Purpose.NewGame
                    && context.purpose != Purpose.NewMap)
                {
                    why = $"the loaded context purpose is {context.purpose}, which is not a load of a save";
                    return false;
                }
                var guid = NormaliseGuid(context.instigatorGuid.ToString());
                if (guid == null)
                {
                    why = "the loaded context carries no parseable instigator GUID";
                    return false;
                }
                if (guid != kSaveGuid)
                {
                    why = $"the loaded save is {guid}, not the pinned {kSaveGuid}";
                    return false;
                }
            }
            catch (Exception e)
            {
                why = "the loaded context is unreadable: " + e.GetBaseException().Message;
                return false;
            }
            return true;
        }

        /// <summary>
        /// May this session edit the loaded city for the role that owns `path`?
        ///
        /// Four checks, in the order that makes the log line useful: the file exists, it
        /// was written for this city, it is not stale or future-dated, and the pinned save
        /// is the one the world actually has. `why` is always set to a sentence fit for a
        /// log line.
        /// </summary>
        internal static bool ArmAllows(string path, out string why)
        {
            why = null; // Set(ref why, ...) needs an initialized variable.
            var name = Path.GetFileName(path);
            if (!ExistsQuietly(path))
            {
                Set(ref why, $"no {name}: this session was not armed by tools/testcity.py");
                return false;
            }

            string text;
            try { text = File.ReadAllText(path); }
            catch (Exception e)
            {
                Set(ref why, $"could not read {name}: {e.GetBaseException().Message}");
                return false;
            }
            var guid = NormaliseGuid(text);
            if (guid != kSaveGuid)
            {
                Set(ref why, $"{name} does not carry the pinned GUID (content "
                             + (text == null ? "null" : $"'{Shrink(text)}'") + ")");
                return false;
            }

            DateTime written;
            try { written = File.GetLastWriteTimeUtc(path); }
            catch (Exception e)
            {
                Set(ref why, $"could not read {name}'s timestamp: {e.GetBaseException().Message}");
                return false;
            }
            var age = DateTime.UtcNow - written;
            if (age < -kClockSkew)
            {
                // A future timestamp is not a fresh arm. Leaving the file in place would let
                // every later check judge it "younger than lifetime" forever.
                Set(ref why, $"{name} is dated {(-age).TotalMinutes:F0} min in the future; "
                             + "refusing and discarding it");
                DeleteQuietly(path);
                return false;
            }
            if (age > kArmLifetime)
            {
                Set(ref why, $"{name} is {age.TotalMinutes:F0} min old; discarding it");
                DeleteQuietly(path);
                return false;
            }

            if (!IsLive(out var liveWhy))
            {
                Set(ref why, liveWhy + " (armed, but not for this world)");
                return false;
            }

            why = $"armed for {kSaveGuid}";
            return true;
        }

        private static void Set(ref string why, string value)
        {
            why = value;
            s_LastRefusal = value;
        }

        private static string Shrink(string text)
        {
            var t = text.Trim().Replace("\r", " ").Replace("\n", " ");
            return t.Length <= 40 ? t : t.Substring(0, 40) + "...";
        }

        private static bool ExistsQuietly(string path)
        {
            try { return File.Exists(path); } catch { return false; }
        }

        private static void DeleteQuietly(string path)
        {
            try { if (File.Exists(path)) File.Delete(path); } catch { /* the log is the record */ }
        }
    }
}
