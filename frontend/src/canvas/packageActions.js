// SPDX-License-Identifier: AGPL-3.0-or-later
// What a package's frame may do (plan 38): FlowView provides it, PackageFrame injects it.
// { readOnly: Ref<boolean>, chosen: Ref<ids of the packages chosen whole>, fold(packageId, folded), rename(packageId, name),
// unpack(packageId), remove(packageId), zoom() -> the canvas's zoom, moving(packageId, dx, dy) as its head is dragged
// (canvas units from where it began), moved(kept) when it is let go (not kept: given up), measured(packageId, width): the
// width its head takes }.
export const PACKAGE_ACTIONS = Symbol("flowyard package actions");
