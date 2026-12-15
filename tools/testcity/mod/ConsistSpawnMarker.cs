using Unity.Entities;

namespace Cs1crpTestCity
{
    /// <summary>
    /// Stamped onto the consist controller this system asks the game to create, so the
    /// created entity can be found again after the command buffer has played back.
    ///
    /// WHY A MARKER AND NOT THE RETURN VALUE
    /// `TransportVehicleSelectData.CreateVehicle` builds its entities through an
    /// `EntityCommandBuffer`, so the `Entity` it returns is *deferred* — it carries a
    /// negative index until playback assigns the real one. `EntityManager.Exists(deferred)`
    /// is therefore meaningless (it is false even on total success), and a query for
    /// "the newest train in the world" would happily pick up a vanilla train that spawned
    /// in the same frame. Two bugs, one cause: the returned handle is not an identity.
    ///
    /// The marker is added in the same command buffer, so it lands on the same entity in
    /// the same playback. Querying for it afterwards yields a real, unique entity — and
    /// exactly one, because the arm file is single-use and this run spawns one consist.
    ///
    /// It is deliberately never removed. Nothing in the game reads it, it costs one byte
    /// per train, and its presence after the run is what lets a later read-back tell "the
    /// train this verb made" from "a train that was already here".
    /// </summary>
    public struct ConsistSpawnMarker : IComponentData
    {
    }
}
