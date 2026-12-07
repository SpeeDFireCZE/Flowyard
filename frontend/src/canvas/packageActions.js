// SPDX-License-Identifier: AGPL-3.0-or-later
// What a package's frame may do (plan 38): FlowView provides it, PackageFrame injects it.
// { readOnly: Ref<boolean>, fold(packageId, folded), rename(packageId, name), unpack(packageId), remove(packageId), zoom() -> the
// canvas's zoom, moving(packageId, dx, dy) as its head is dragged (canvas units from where it began), moved(packageId,
// dx, dy) when it is let go }.
export const PACKAGE_ACTIONS = Symbol("flowyard package actions");
